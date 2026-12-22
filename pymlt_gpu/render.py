"""Render an MLT project on the GPU straight to the delivery file (no master):

1. validate the project (DTD + MLT metadata), stop on errors;
2. audio only to WAV (video_off=1, fast) -> integrated loudness -> gain to the target (default -14 LUFS);
3. video only on the GPU: `-consumer qglsl` (offscreen GL for movit) with `0.mlt_image_format=yuv420p10` (REQUIRED:
   without it movit's output branch converts BT.2020 to Rec.709 primaries and the file is still tagged BT.2020, so
   saturated colours shift and over-saturate), encoded by NVENC (AV1 by default, 10-bit, HLG tags);
4. ffmpeg mux: video stream copy limited to the project's frame count (not -shortest, which drops the last frame
   when the WAV is a fraction of a frame shorter) + the WAV with the gain, encoded to Opus.

HDR10 (`Encode(transfer="pq")`): step 3 renders an HLG intermediate and step 4 converts it to PQ with mastering metadata
and an optional HDR-to-SDR LUT instead of copying it (hdr10.py).
"""
from __future__ import annotations

import os
import re
import resource
import subprocess
import tempfile
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, replace
from pathlib import Path

from . import hdr10, runtime, shadows
from .validate import validate


@dataclass
class Encode:
    vcodec: str = "auto"            # HLG/SDR: av1_nvenc (auto) or hevc_nvenc; PQ: libsvtav1 (auto) or hevc_nvenc
    preset: str = "p6"              # NVENC preset
    cq: int | None = None           # None = 18, or 16 for PQ with hevc_nvenc; the CRF of libsvtav1
    gop: int = 120
    acodec: str = "libopus"
    abitrate: str = "320k"
    lufs: float | None = -14.0      # None: no loudness normalisation
    memory_max: str = "auto"        # safety cap; "auto" = 20G, or 70 % of the RAM on smaller machines
    autoclose: bool = True          # close each clip once the play head has passed it (bounded memory)
    decoder_threads: int | None = 2  # MLT_AVFORMAT_THREADS per source decoder; 0/None = FFmpeg's (one per core)
    jobs: int = 0                   # parallel melts in the video pass; 0 = auto (free VRAM + RAM cap, at most 3)
    chunk_seconds: float = 30.0     # length of the timeline pieces the workers take in order
    stall_seconds: float = 180.0    # stop a melt whose frame counter and output haven't grown this long; 0 = never
    retries: int = 2                # a failed or stuck melt is rerun this many times, then the render fails
    video_only: bool = True         # the video pass renders a copy without the audio tracks (same video, faster)
    gpu_shadows: bool = True        # rounded corners + shadow in one GPU filter where the runtime has it (shadows.py)
    transfer: str = "hlg"           # "hlg" (what the project is; SDR projects stay SDR) or "pq" (HDR10)
    hdr_metadata: str | hdr10.HdrMetadata = "auto"  # PQ: "auto" = measured, "none", "PEAK,MAXCLL,MAXFALL" or HdrMetadata
    sdr_lut: str | Path = "none"    # PQ in .mkv: "default", a .cube file or "none"
    hlg_vcodec: str = "auto"        # PQ: encoder of the HLG intermediate; auto = the NVENC one of the same codec
    hlg_cq: int = 14                # PQ: its quality

    @classmethod
    def youtube(cls, **kw) -> "Encode":
        """The combination tested on YouTube: PQ, measured metadata, the default LUT, AV1. The output must be .mkv."""
        return cls(**{"transfer": "pq", "sdr_lut": "default", **kw})

    def __post_init__(self):
        if self.memory_max == "auto":
            self.memory_max = default_memory_max()
        if self.transfer not in ("hlg", "pq"):
            raise ValueError(f"transfer {self.transfer!r}: expected hlg or pq")
        pq = self.transfer == "pq"
        if self.vcodec == "auto":
            self.vcodec = "libsvtav1" if pq else "av1_nvenc"
        if self.cq is None:
            self.cq = hdr10.DEFAULT_CQ.get(self.vcodec, 18) if pq else 18
        if not pq:
            if self.sdr_lut != "none":
                raise ValueError("an SDR LUT needs --transfer pq (YouTube ignored one attached to an HLG file)")
            if self.hdr_metadata != "auto":
                raise ValueError("HDR metadata needs --transfer pq (HLG doesn't use it)")
            if self.vcodec == "libsvtav1":
                raise ValueError("libsvtav1 is only for --transfer pq; HLG and SDR are encoded by NVENC while rendering")
            return
        if self.vcodec not in hdr10.VCODECS:
            raise ValueError(f"PQ is encoded with {' or '.join(hdr10.VCODECS)}, not {self.vcodec}"
                             + (" (it leaves the HDR metadata out of the video stream)" if self.vcodec == "av1_nvenc" else ""))
        if self.hlg_vcodec == "auto":
            self.hlg_vcodec = "hevc_nvenc" if self.vcodec == "hevc_nvenc" else "av1_nvenc"
        if isinstance(self.hdr_metadata, str) and self.hdr_metadata not in ("auto", "none"):
            self.hdr_metadata = hdr10.HdrMetadata.parse(self.hdr_metadata)
        if self.sdr_lut != "none":
            hdr10.check_lut(self.sdr_lut)

    def intermediate(self) -> "Encode":
        """The options of the HLG video pass behind a PQ render."""
        return replace(self, transfer="hlg", vcodec=self.hlg_vcodec, cq=self.hlg_cq, sdr_lut="none", hdr_metadata="auto")


def render_copy(project: Path, dst: Path, video_only: bool = False, autoclose: bool = True, gpu_shadows: bool = False,
                log=print) -> Path:
    """The copy of `project` that melt renders: every playlist gets `autoclose=1`, and `<mlt root>` points at the
    project's folder so relative resources still resolve from `dst`.

    Without autoclose, melt keeps every clip's decoder (its threads and frame buffers) open until it exits, so memory
    grows with every clip the play head reaches: a 41186-frame 4K edit with 188 producers hit a 20 GB cap at frame
    7607. With it, MLT's playlist closes the clips behind the play head (it only works for sequential playback, which
    is what a render is) and memory stays flat. Shotcut itself must not get this property (it breaks scrubbing back),
    so it is added to the render copy only. Output is bit-identical.

    video_only=True is the copy for the video pass, whose audio is thrown away (`an=1`) but which MLT still computes:
    the `multi` consumer behind `qglsl` pulls every frame's audio on the one render thread (decode, mix, rnnoise).
    The audio-only tracks (`hide="video"`) become one blank of the same length (track indices, and so the
    transitions, stay the same) and every avformat producer gets `audio_index=-1`. The video is bit-identical.

    gpu_shadows=True replaces `qtcrop` + `dropshadow` pairs with `movit.rounded_shadow` where it draws the same
    (shadows.py); the runtime must have that filter."""
    tree = ET.parse(project)
    root = tree.getroot()
    if not root.get("root"):
        root.set("root", str(project.resolve().parent))
    if video_only:
        _strip_audio(root)
    if gpu_shadows:
        shadows.to_gpu(root, log)
    for pl in (root.iter("playlist") if autoclose else ()):
        props = {p.get("name"): p for p in pl.findall("property")}
        if "autoclose" in props:
            props["autoclose"].text = "1"
        else:
            e = ET.Element("property", name="autoclose")
            e.text = "1"
            e.tail = pl.text
            pl.insert(0, e)
    tree.write(dst, encoding="utf-8", xml_declaration=True)
    return dst


def _strip_audio(root: ET.Element) -> None:
    playlists = {pl.get("id"): pl for pl in root.iter("playlist")}
    for tr in root.iter("tractor"):
        for t in tr.findall("track"):
            pl = playlists.get(t.get("producer"))
            if pl is None or t.get("hide") not in ("video", "both"):
                continue
            length = 0
            for e in list(pl):
                if e.tag == "blank":
                    length += int(e.get("length"))
                elif e.tag == "entry":
                    length += int(e.get("out")) - int(e.get("in")) + 1
                else:
                    continue
                pl.remove(e)
            if length:
                ET.SubElement(pl, "blank", length=str(length))
    for p in list(root.iter("producer")) + list(root.iter("chain")):
        props = {q.get("name"): q for q in p.findall("property")}
        svc = props.get("mlt_service")
        if svc is None or not (svc.text or "").startswith("avformat"):
            continue
        if "audio_index" in props:
            props["audio_index"].text = "-1"
        else:
            e = ET.SubElement(p, "property", name="audio_index")
            e.text = "-1"
            # properties first: keep the new one before the producer's filters
            p.remove(e)
            p.insert(len(p.findall("property")), e)


def peak_rss_gb() -> float:
    """Largest resident set of any finished child (melt runs in-process under `systemd-run --scope`)."""
    return resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss / 1024 / 1024


def project_frames(path: Path) -> tuple[int, bool]:
    root = ET.parse(path).getroot()
    t = list(root.iter("tractor"))[-1]
    hlg = any(p.get("name") == "shotcut:colorTransfer" and (p.text or "") == "arib-std-b67" for p in t.findall("property"))
    return int(t.get("out")) + 1, hlg


def loudness(path: Path) -> tuple[float, float]:
    e = subprocess.run([runtime.tool("ffmpeg"), "-nostats", "-i", str(path), "-map", "0:a:0", "-af", "ebur128=peak=true",
                        "-f", "null", "-"], capture_output=True, text=True).stderr
    summary = e[e.rfind("Summary:"):]
    i = float(re.search(r"I:\s+(-?[\d.]+) LUFS", summary).group(1))
    m = re.search(r"Peak:\s+(-?[\d.inf]+) dBFS", summary)
    return i, float(m.group(1)) if m else float("nan")


def project_fps(path: Path) -> float:
    prof = ET.parse(path).getroot().find("profile")
    if prof is None:
        return 60.0
    return int(prof.get("frame_rate_num", 60)) / int(prof.get("frame_rate_den", 1))


def plan_chunks(n: int, jobs: int, chunk_frames: int, gop: int) -> list[tuple[int, int]]:
    """Split frames 0..n-1 into contiguous [in, out] pieces for `jobs` parallel workers, taken in order.

    One piece when jobs <= 1. Otherwise pieces of about chunk_frames, never fewer than 2 * jobs of them, each a
    multiple of the GOP (the joined stream then has its keyframes where a single pass puts them). The last
    2 * jobs pieces are a quarter of that size: rows of an edit render at very different speeds, and small pieces at
    the end keep every worker busy until the last frame instead of one worker finishing a long piece alone."""
    if jobs <= 1 or n <= gop:
        return [(0, n - 1)]
    up = lambda f: max(gop, -(-f // gop) * gop)  # noqa: E731
    size = up(min(chunk_frames, -(-n // (2 * jobs))))
    small = up(size // 4)
    tail = min(n, 2 * jobs * small)
    out, a = [], 0
    while a < n:
        step = size if a + size <= n - tail else small
        out.append((a, min(a + step, n) - 1))
        a += step
    return out


def count_frames(path: Path) -> int:
    r = subprocess.run([runtime.tool("ffprobe"), "-v", "error", "-select_streams", "v:0", "-count_packets", "-show_entries",
                        "stream=nb_read_packets", "-of", "csv=p=0", str(path)], capture_output=True, text=True)
    try:
        return int(r.stdout.strip().split(",")[0])
    except ValueError:
        return -1


def video_args(src: Path, dst: Path, enc: Encode, hlg: bool, span: tuple[int, int] | None = None) -> list[str]:
    args = [str(src)]
    if span:
        args += [f"in={span[0]}", f"out={span[1]}"]
    args += ["-consumer", "qglsl", f"0=avformat:{dst}", "terminate_on_pause=1", "real_time=-1",
             "0.mlt_image_format=yuv420p10", "0.f=mp4", "0.an=1", f"0.vcodec={enc.vcodec}", "0.pix_fmt=p010le",
             f"0.preset={enc.preset}", "0.tune=hq", "0.rc=vbr", f"0.cq={enc.cq}", f"0.g={enc.gop}"]
    if hlg:
        # Never add colorspace=2020 here: it resets the profile to PAL and leaks memory with audio.
        args += ["0.color_primaries=bt2020", "0.color_trc=arib-std-b67"]
    return args


VRAM_PER_WORKER_MIB = 2000   # measured: ~2.0 GB per 4K60 HLG melt (movit textures + NVENC), RTX 4070 laptop
RAM_PER_WORKER = 6.5 * 2**30  # measured: 5.3-7.4 GB RSS peak per worker on a 4K60 edit
MAX_AUTO_JOBS = 3            # 4 was slower than 3 (8 GB card, 20G shared cap; likely RAM reclaim, not proven)


def _size_bytes(s: str) -> int | None:
    """systemd-style size (20G, 512M, 1T or bytes) to bytes; None for anything else (infinity)."""
    s = s.strip().upper()
    mult = {"K": 2**10, "M": 2**20, "G": 2**30, "T": 2**40}.get(s[-1:], 1)
    try:
        return int(float(s[:-1] if mult > 1 else s) * mult)
    except (ValueError, OverflowError):
        return None


MEMORY_MAX_DEFAULT = 20 * 2**30  # enough for 3 workers on a long 4K60 edit (slice peak 18-20 GB measured)
MEMORY_MAX_RAM_SHARE = 0.7       # on machines with less RAM: this share of it, so the desktop keeps the rest


def _mem_total(meminfo: Path = Path("/proc/meminfo")) -> int | None:
    try:
        for line in meminfo.read_text().splitlines():
            if line.startswith("MemTotal:"):
                return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return None


def default_memory_max(total: int | None = None) -> str:
    """The memory cap for "auto": 20G, or 70 % of the RAM where that is less (a 16 GB machine gets 11G, so 1 worker
    instead of 3 that would be OOM-killed); 20G when the RAM can't be read."""
    total = _mem_total() if total is None else total
    if total is None or total * MEMORY_MAX_RAM_SHARE >= MEMORY_MAX_DEFAULT:
        return "20G"
    return f"{max(1, int(total * MEMORY_MAX_RAM_SHARE / 2**30))}G"


def auto_jobs(log=print, memory_max: str = "20G") -> int:
    """Workers that fit both in the GPU's free memory now (about 2 GB each, 150 MB spare) and in the shared memory
    cap (about 6.5 GB each), at most 3; 1 without nvidia-smi. Too many workers slow every worker down, so this errs
    low."""
    try:
        r = subprocess.run(["nvidia-smi", "--query-gpu=memory.free", "--format=csv,noheader,nounits"],
                           capture_output=True, text=True, timeout=20)
        free = int(r.stdout.split()[0])
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        log("video pass: no nvidia-smi, 1 worker")
        return 1
    cap = _size_bytes(memory_max)
    by_ram = MAX_AUTO_JOBS if cap is None else int(cap // RAM_PER_WORKER)
    jobs = max(1, min(MAX_AUTO_JOBS, (free - 150) // VRAM_PER_WORKER_MIB, by_ram))
    log(f"video pass: {free} MiB of GPU memory free, memory cap {memory_max} -> {jobs} worker{'s' if jobs > 1 else ''}")
    return jobs


ENCODER_ERRORS = re.compile(rb"EncodePicture failed|error with video encode|OpenEncodeSessionEx failed|"
                            rb"Failed locking bitstream buffer", re.IGNORECASE)
_FRAME = re.compile(rb"Current Frame:\s*(\d+)")
POLL_SECONDS = 0.5   # how often running melts are checked
KILL_GRACE = 10.0    # seconds between SIGTERM and SIGKILL, and the longest wait after SIGKILL
RETRY_DELAY = 10.0   # seconds before retry k (times k): a busy encoder may free up


class LogWatch:
    """Follows a melt log as it grows: the last "Current Frame" it printed and the first encoder error line.

    melt keeps printing frames after NVENC fails (`EncodePicture failed!: unsupported device (2)` when other GPU jobs
    hold the encoder), then hangs without exiting, so the log is read for errors as well as for progress."""

    def __init__(self, path: Path):
        self.path, self.offset, self.tail = path, 0, b""
        self.frame, self.error = -1, None

    def poll(self) -> None:
        try:
            with open(self.path, "rb") as f:
                f.seek(self.offset)
                new = f.read()
        except OSError:
            return
        self.offset += len(new)
        buf = self.tail + new
        frames = _FRAME.findall(buf)
        if frames:
            self.frame = max(self.frame, int(frames[-1]))
        if self.error is None and (m := ENCODER_ERRORS.search(buf)):
            a = max(buf.rfind(b"\n", 0, m.start()), buf.rfind(b"\r", 0, m.start())) + 1
            ends = [i for i in (buf.find(b"\n", m.end()), buf.find(b"\r", m.end())) if i >= 0]
            self.error = buf[a:min(ends) if ends else len(buf)].decode(errors="replace").strip()
        self.tail = buf[-256:]  # a line split between two reads is still matched


@dataclass
class Piece:
    """One melt of the video pass: frames `span` of the timeline (None: all of it) to `out`, logged to `log`."""
    span: tuple[int, int] | None
    frames: int
    out: Path
    log: Path
    label: str


@dataclass
class _Attempt:
    piece: Piece
    n: int                  # 1 for the first run, 2 for the first retry...
    proc: subprocess.Popen
    lf: object
    watch: LogWatch
    t0: float
    moved: float            # last time the frame counter or the output grew
    frame: int = -1
    size: int = -1


def stop_melt(p: subprocess.Popen, log=print, grace: float | None = None) -> bool:
    """SIGTERM, then SIGKILL after `grace` seconds; False (and a warning) if it still hasn't exited after that,
    e.g. stuck in the GPU driver: it is then left behind rather than waited on forever."""
    grace = KILL_GRACE if grace is None else grace
    if p.poll() is not None:
        return True
    for sig in (p.terminate, p.kill):
        sig()
        try:
            p.wait(grace)
            return True
        except subprocess.TimeoutExpired:
            pass
    log(f"WARN  melt pid {p.pid} did not exit {grace:.0f}s after SIGKILL (stuck in the driver?); not waiting for it")
    return False


def _attempt_log(log: Path, n: int) -> Path:
    return log.with_name(f"{log.stem}.attempt{n}{log.suffix}")


def run_pieces(d: Path, src: Path, pieces: list[Piece], enc: Encode, hlg: bool, jobs: int, env: dict | None,
               log=print, slice_unit: str | None = None) -> None:
    """Run one melt per piece, `jobs` at a time, in order, and watch each one. A melt is stopped (stop_melt) when

    - its log reports an encoder error (ENCODER_ERRORS: melt goes on printing frames, then hangs), or
    - neither its frame counter nor its output file has grown for `enc.stall_seconds` (0 = no limit), or
    - it exits with an error or the wrong number of frames,

    and rerun up to `enc.retries` times, `RETRY_DELAY * k` seconds later; the log of each failed attempt is kept
    next to it (`0002.attempt1.log`). After the last retry the render fails with the piece's log path. The other
    workers keep running while one waits for its retry."""
    pending: list[tuple[int, int, float]] = [(k, 1, 0.0) for k in range(len(pieces))]  # piece, attempt, not before
    running: dict[int, _Attempt] = {}
    try:
        while pending or running:
            while len(running) < jobs:
                nxt = next((e for e in pending if e[2] <= time.time()), None)
                if nxt is None:
                    break
                pending.remove(nxt)
                k, n, _ = nxt
                pc = pieces[k]
                lf = open(pc.log, "w")
                p = runtime.popen_melt(d, video_args(src, pc.out, enc, hlg, pc.span), slice_unit=slice_unit,
                                       memory_max=enc.memory_max, stdout=lf, stderr=subprocess.STDOUT, env_extra=env)
                now = time.time()
                running[k] = _Attempt(pc, n, p, lf, LogWatch(pc.log), now, now)
            time.sleep(POLL_SECONDS)
            for k, a in list(running.items()):
                rc = a.proc.poll()
                a.watch.poll()
                now = time.time()
                size = a.piece.out.stat().st_size if a.piece.out.exists() else -1
                if a.watch.frame > a.frame or size > a.size:
                    a.frame, a.size, a.moved = max(a.frame, a.watch.frame), max(a.size, size), now
                reason, hint = None, ""
                if a.watch.error:
                    reason = f"encoder error: {a.watch.error}"
                elif rc is None:
                    if not (enc.stall_seconds and now - a.moved > enc.stall_seconds):
                        continue
                    reason = (f"no progress for {now - a.moved:.0f}s (last frame {a.frame}; "
                              f"--stall-seconds {enc.stall_seconds:g})")
                else:
                    want = a.piece.frames
                    got = count_frames(a.piece.out) if a.piece.out.exists() else -1
                    if rc or got < want or (a.piece.span and got != want):
                        reason = f"rc {rc}, {got}/{want} frames"
                        if rc in (137, -9):
                            hint = (" (rc 137 = out of memory: keep autoclose on, fewer --jobs, --decoder-threads 1, "
                                    "close other apps)")
                del running[k]
                if reason is None:
                    a.lf.close()
                    dt = max(now - a.t0, 1e-3)
                    if a.piece.span:
                        log(f"  {a.piece.label}: {dt:.0f}s ({a.piece.frames / dt:.1f} fps)"
                            + (f", attempt {a.n}" if a.n > 1 else ""))
                    continue
                stop_melt(a.proc, log)
                a.lf.close()
                if a.n > enc.retries:
                    earlier = [str(_attempt_log(a.piece.log, j)) for j in range(1, a.n)]
                    raise SystemExit(f"{a.piece.label} failed after {a.n} attempt(s), last: {reason}; see "
                                     f"{a.piece.log}" + (f" (earlier attempts: {', '.join(earlier)})" if earlier
                                                          else "") + hint)
                kept = _attempt_log(a.piece.log, a.n)
                a.piece.log.replace(kept)
                if a.piece.out.exists():
                    a.piece.out.unlink()
                delay = RETRY_DELAY * a.n
                log(f"  {a.piece.label}: {reason} -> stopped, retry {a.n}/{enc.retries} in {delay:.0f}s "
                    f"(log {kept}){hint}")
                pending.insert(0, (k, a.n + 1, time.time() + delay))
    finally:
        for a in running.values():
            stop_melt(a.proc, log)
            a.lf.close()


def video_pass(d: Path, src: Path, video: Path, n: int, hlg: bool, enc: Encode, work: Path, env: dict | None,
               fps: float, log=print, window: tuple[int, int] | None = None) -> None:
    """The GPU video pass: one melt for the whole timeline (jobs=1), or `jobs` melts at once, each rendering
    pieces of the timeline (in/out) to its own file, joined losslessly with ffmpeg's concat demuxer. Every melt is
    watched and retried (run_pieces), so a failing or stuck one is never waited on forever.

    Why parallel: in GPU mode MLT renders every frame on one thread (decode hand-off, CPU filters such as qtcrop and
    dropshadow, uploads, the movit chain, the 10-bit read-back), so one melt keeps the GPU 20-30 % busy at best, and
    MLT's own parallel mode (real_time=-N) breaks movit ("no conversion from ... to glsl"). Separate processes each
    get their own GL context, decoders and NVENC session. All workers share one memory cap (a systemd slice)."""
    jobs = enc.jobs or auto_jobs(log, enc.memory_max)
    start = window[0] if window else 0
    chunks = [(a + start, b + start) for a, b in plan_chunks(n, jobs, round(enc.chunk_seconds * fps), enc.gop)]
    if len(chunks) == 1:
        run_pieces(d, src, [Piece(window, n, video, work / "melt-video.log", "video render")], enc, hlg, 1, env, log)
        return

    cdir = Path(tempfile.mkdtemp(prefix="chunks-", dir=work))  # fresh per run: logs of earlier runs stay
    unit = runtime.memory_slice(f"pymlt-gpu-{os.getpid()}", enc.memory_max)
    log(f"video pass: {len(chunks)} pieces of {chunks[0][1] - chunks[0][0] + 1} frames, {jobs} parallel workers")
    files = [cdir / f"{i:04d}.mp4" for i in range(len(chunks))]
    pieces = [Piece(span, span[1] - span[0] + 1, files[i], cdir / f"{i:04d}.log",
                    f"piece {i} (frames {span[0]}-{span[1]})") for i, span in enumerate(chunks)]
    try:
        run_pieces(d, src, pieces, enc, hlg, jobs, env, log, slice_unit=unit)
    finally:
        peak = runtime.slice_memory_peak(unit)
        if unit:
            subprocess.run(["systemctl", "--user", "revert", unit], capture_output=True)
    if peak:
        log(f"video pass: peak memory of all workers {peak:.1f} GB")
    lst = cdir / "list.txt"
    lst.write_text("".join(f"file '{f}'\n" for f in files))
    subprocess.run([runtime.tool("ffmpeg"), "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(lst), "-map", "0:v:0",
                    "-c", "copy", str(video)], check=True)
    got = count_frames(video)
    if got != n:
        raise SystemExit(f"joined video has {got} frames, expected {n}")
    for f in files:
        f.unlink()


def check_target(enc: Encode, out: Path, hlg: bool) -> None:
    """Stop before rendering if `out` or the project can't hold what `enc` asks for."""
    if enc.transfer != "pq":
        return
    if not hlg:
        raise SystemExit("--transfer pq needs an HLG project; this one is SDR (Project(hlg=True), or in Shotcut a video "
                         "mode with HLG transfer). Render it without --transfer pq")
    if enc.sdr_lut != "none" and out.suffix.lower() != ".mkv":
        raise SystemExit(f"{out.name}: " + hdr10.NO_LUT_IN_MP4.format(name=out.suffix or "this name"))
    if out.suffix.lower() not in (".mkv", ".mp4"):
        raise SystemExit(f"{out.name}: PQ output is .mkv or .mp4")


def _pq_output(ffmpeg: str, video: Path, enc: Encode, work: Path, log) -> tuple[list[str], list[str]]:
    """Tag the HLG intermediate and return (video options, attachment options) of the final ffmpeg command."""
    md = enc.hdr_metadata
    if md == "auto":
        md = hdr10.measure(ffmpeg, video, *hdr10.size(video), log)
    if md == "none":
        md = None
    else:
        hdr10.add_metadata(video, md)
    attach = []
    if enc.sdr_lut != "none":
        cube = work / hdr10.LUT_NAME
        text = hdr10.default_lut() if enc.sdr_lut == "default" else Path(enc.sdr_lut).read_text(errors="replace")
        cube.write_text(text)
        attach = ["-attach", str(cube), "-metadata:s:t", f"mimetype={hdr10.LUT_MIME}"]
        n = hdr10.lut_size(text)
        log(f"SDR LUT: {enc.sdr_lut} ({n} points)"
            + ("" if n == hdr10.LUT_SIZE else f"; only {hdr10.LUT_SIZE} points have worked on YouTube"))
        if md is None:
            log("WARN  an SDR LUT without HDR metadata: YouTube has only been seen using the LUT when both are there")
    return hdr10.encode_args(enc.vcodec, enc.cq, enc.gop, enc.preset, md), attach


def render(project: Path, out: Path, mlt_dir: Path | None = None, enc: Encode = Encode(),
           work: Path | None = None, skip_validate: bool = False, log=print,
           frames: tuple[int, int] | None = None) -> Path:
    """frames=(first, last): render only that window of the timeline (a quick check; loudness is measured on it)."""
    project, out = project.resolve(), out.resolve()
    if out.exists():
        raise SystemExit(f"refusing to overwrite {out}")
    d = runtime.mlt_dir(mlt_dir)
    n, hlg = project_frames(project)
    check_target(enc, out, hlg)
    pq = enc.transfer == "pq"
    ffmpeg = hdr10.find_ffmpeg(enc.vcodec, enc.hdr_metadata != "none") if pq else runtime.tool("ffmpeg")
    if frames:
        if not 0 <= frames[0] <= frames[1] < n:
            raise SystemExit(f"frames {frames[0]}-{frames[1]} outside the project's 0-{n - 1}")
        n = frames[1] - frames[0] + 1
    work = (work or out.parent / f".{out.stem}.work").resolve()
    work.mkdir(parents=True, exist_ok=True)
    log(f"== {project.name}: {n} frames, {'HLG' + (' -> PQ' if pq else '') if hlg else 'SDR'} -> {out}")

    if not skip_validate:
        rep = validate(project, runtime.metadata_dir(d))
        for w in rep.warnings:
            log("WARN  " + w)
        if not rep.ok:
            for e in rep.errors:
                log("ERROR " + e)
            raise SystemExit("validation failed")

    src = render_copy(project, work / f"{project.stem}.render.mlt", autoclose=enc.autoclose)
    vsrc = render_copy(project, work / f"{project.stem}.video.mlt", video_only=enc.video_only, autoclose=enc.autoclose,
                       gpu_shadows=enc.gpu_shadows and shadows.supported(d), log=log)
    span = [f"in={frames[0]}", f"out={frames[1]}"] if frames else []
    env = {"MLT_AVFORMAT_THREADS": str(enc.decoder_threads)} if enc.decoder_threads else None

    # The audio pass (CPU only) runs while the GPU renders the video.
    wav = work / "audio.wav"
    t0 = time.time()
    alog = open(work / "melt-audio.log", "w")
    audio = runtime.popen_melt(d, [str(src)] + span + ["-consumer", f"avformat:{wav}", "video_off=1", "vn=1",
                                   "acodec=pcm_s24le", "ar=48000", "channels=2"], stdout=alog,
                               stderr=subprocess.STDOUT, env_extra=env)
    video = work / "video.mp4"
    try:
        video_pass(d, vsrc, video, n, hlg, enc.intermediate() if pq else enc, work, env, project_fps(project), log, frames)
    except BaseException:
        audio.terminate()
        audio.wait()
        raise
    dt = time.time() - t0
    log(f"video pass {dt:.0f}s ({n / dt:.1f} fps), peak RSS {peak_rss_gb():.1f} GB")
    rc = audio.wait()
    alog.close()
    if rc or not wav.exists():
        raise SystemExit(f"audio pass failed (rc {rc}), see {work / 'melt-audio.log'}")
    gain = 0.0
    if enc.lufs is not None:
        i, _ = loudness(wav)
        gain = round(enc.lufs - i, 2)
        log(f"audio pass done {time.time() - t0:.0f}s after the start: {i} LUFS -> gain {gain:+.2f} dB")

    vopts, attach = _pq_output(ffmpeg, video, enc, work, log) if pq else (["-c:v", "copy"], [])
    cmd = [ffmpeg, "-v", "error", "-i", str(video), "-i", str(wav), "-map", "0:v:0", "-map", "1:a:0",
           "-frames:v", str(n), *vopts]
    if gain:
        cmd += ["-af", f"volume={gain}dB"]
    cmd += ["-c:a", enc.acodec, "-b:a", enc.abitrate, *attach]
    if out.suffix.lower() != ".mkv":
        cmd += ["-movflags", "+faststart"]
    if not pq:
        subprocess.run(cmd + [str(out)], check=True)
    else:       # minutes of encoding: show progress, and leave no half-written file under the final name
        part = out.with_name(f".{out.stem}.part{out.suffix}")
        t0 = time.time()
        subprocess.run(cmd + ["-stats", "-stats_period", "20", "-y", str(part)], check=True)
        part.rename(out)
        dt = time.time() - t0
        log(f"PQ pass ({enc.vcodec}) {dt:.0f}s ({n / dt:.1f} fps)")
    return out
