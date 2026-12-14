"""Render an MLT project on the GPU straight to the delivery file (no master):

1. validate the project (DTD + MLT metadata), stop on errors;
2. audio only to WAV (video_off=1, fast) -> integrated loudness -> gain to the target (default -14 LUFS);
3. video only on the GPU: `-consumer qglsl` (offscreen GL for movit) with `0.mlt_image_format=yuv420p10` (REQUIRED:
   without it movit's output branch converts BT.2020 to Rec.709 primaries and the file is still tagged BT.2020, so
   saturated colours shift and over-saturate), encoded by NVENC (AV1 by default, 10-bit, HLG tags);
4. ffmpeg mux: video stream copy limited to the project's frame count (not -shortest, which drops the last frame
   when the WAV is a fraction of a frame shorter) + the WAV with the gain, encoded to Opus.
"""
from __future__ import annotations

import re
import resource
import subprocess
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

from . import runtime
from .validate import validate


@dataclass
class Encode:
    vcodec: str = "av1_nvenc"       # or hevc_nvenc
    preset: str = "p6"
    cq: int = 18
    gop: int = 120
    acodec: str = "libopus"
    abitrate: str = "320k"
    lufs: float | None = -14.0      # None: no loudness normalisation
    memory_max: str = "20G"         # safety cap; with autoclose a long 4K edit peaks well under it
    autoclose: bool = True          # close each clip once the play head has passed it (bounded memory)
    decoder_threads: int | None = 2  # MLT_AVFORMAT_THREADS per source decoder; 0/None = FFmpeg's (one per core)


def render_copy(project: Path, dst: Path) -> Path:
    """The copy of `project` that melt renders: every playlist gets `autoclose=1`, and `<mlt root>` points at the
    project's folder so relative resources still resolve from `dst`.

    Without autoclose, melt keeps every clip's decoder (its threads and frame buffers) open until it exits, so memory
    grows with every clip the play head reaches: a 41186-frame 4K edit with 188 producers hit a 20 GB cap at frame
    7607. With it, MLT's playlist closes the clips behind the play head (it only works for sequential playback, which
    is what a render is) and memory stays flat. Shotcut itself must not get this property (it breaks scrubbing back),
    so it is added to the render copy only. Output is bit-identical."""
    tree = ET.parse(project)
    root = tree.getroot()
    if not root.get("root"):
        root.set("root", str(project.resolve().parent))
    for pl in root.iter("playlist"):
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


def peak_rss_gb() -> float:
    """Largest resident set of any finished child (melt runs in-process under `systemd-run --scope`)."""
    return resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss / 1024 / 1024


def project_frames(path: Path) -> tuple[int, bool]:
    root = ET.parse(path).getroot()
    t = list(root.iter("tractor"))[-1]
    hlg = any(p.get("name") == "shotcut:colorTransfer" and (p.text or "") == "arib-std-b67" for p in t.findall("property"))
    return int(t.get("out")) + 1, hlg


def loudness(path: Path) -> tuple[float, float]:
    e = subprocess.run(["ffmpeg", "-nostats", "-i", str(path), "-map", "0:a:0", "-af", "ebur128=peak=true",
                        "-f", "null", "-"], capture_output=True, text=True).stderr
    summary = e[e.rfind("Summary:"):]
    i = float(re.search(r"I:\s+(-?[\d.]+) LUFS", summary).group(1))
    m = re.search(r"Peak:\s+(-?[\d.inf]+) dBFS", summary)
    return i, float(m.group(1)) if m else float("nan")


def render(project: Path, out: Path, mlt_dir: Path | None = None, enc: Encode = Encode(),
           work: Path | None = None, skip_validate: bool = False, log=print) -> Path:
    project, out = project.resolve(), out.resolve()
    if out.exists():
        raise SystemExit(f"refusing to overwrite {out}")
    d = runtime.mlt_dir(mlt_dir)
    work = (work or out.parent / f".{out.stem}.work").resolve()
    work.mkdir(parents=True, exist_ok=True)
    n, hlg = project_frames(project)
    log(f"== {project.name}: {n} frames, {'HLG' if hlg else 'SDR'} -> {out}")

    if not skip_validate:
        rep = validate(project, runtime.metadata_dir(d))
        for w in rep.warnings:
            log("WARN  " + w)
        if not rep.ok:
            for e in rep.errors:
                log("ERROR " + e)
            raise SystemExit("validation failed")

    src = render_copy(project, work / f"{project.stem}.render.mlt") if enc.autoclose else project
    env = {"MLT_AVFORMAT_THREADS": str(enc.decoder_threads)} if enc.decoder_threads else None

    wav = work / "audio.wav"
    t0 = time.time()
    r = runtime.run_melt(d, [str(src), "-consumer", f"avformat:{wav}", "video_off=1", "vn=1",
                             "acodec=pcm_s24le", "ar=48000", "channels=2"], capture_output=True, text=True,
                         env_extra=env)
    if r.returncode or not wav.exists():
        raise SystemExit(f"audio pass failed:\n{r.stderr[-2000:]}")
    gain = 0.0
    if enc.lufs is not None:
        i, _ = loudness(wav)
        gain = round(enc.lufs - i, 2)
        log(f"audio pass {time.time() - t0:.0f}s: {i} LUFS -> gain {gain:+.2f} dB")

    video = work / "video.mp4"
    args = [str(src), "-consumer", "qglsl", f"0=avformat:{video}", "terminate_on_pause=1", "real_time=-1",
            "0.mlt_image_format=yuv420p10", "0.f=mp4", "0.an=1", f"0.vcodec={enc.vcodec}", "0.pix_fmt=p010le",
            f"0.preset={enc.preset}", "0.tune=hq", "0.rc=vbr", f"0.cq={enc.cq}", f"0.g={enc.gop}"]
    if hlg:
        # Never add colorspace=2020 here: it resets the profile to PAL and leaks memory with audio.
        args += ["0.color_primaries=bt2020", "0.color_trc=arib-std-b67"]
    t0 = time.time()
    with open(work / "melt-video.log", "w") as lf:
        r = runtime.run_melt(d, args, memory_max=enc.memory_max, stdout=lf, stderr=subprocess.STDOUT,
                             env_extra=env)
    if r.returncode or not video.exists():
        raise SystemExit(f"video render failed (rc {r.returncode}), see {work / 'melt-video.log'} "
                         "(rc 137 = out of memory: keep autoclose on, try --decoder-threads 1, close other apps)")
    dt = time.time() - t0
    log(f"video pass {dt:.0f}s ({n / dt:.1f} fps), peak RSS {peak_rss_gb():.1f} GB")

    cmd = ["ffmpeg", "-v", "error", "-i", str(video), "-i", str(wav), "-map", "0:v:0", "-map", "1:a:0",
           "-frames:v", str(n), "-c:v", "copy"]
    if gain:
        cmd += ["-af", f"volume={gain}dB"]
    cmd += ["-c:a", enc.acodec, "-b:a", enc.abitrate, "-movflags", "+faststart", str(out)]
    subprocess.run(cmd, check=True)
    return out
