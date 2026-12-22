"""HDR10 (PQ) delivery: the HLG video pass converted to PQ, ST 2086 mastering metadata + MaxCLL/MaxFALL in the video
stream and in the container, and an HDR-to-SDR LUT attached to the MKV.

Why: YouTube nearly copies an HLG signal into its non-HDR version, so graphics white turns grey (186 of 255). From a
PQ file with this metadata and an attached .cube LUT it makes the SDR version with that LUT (white 235-236). What was
tested on YouTube and what was not: docs/hdr10.md.

How the metadata gets in: `mdcv` and `clli` boxes are written into the sample entry of the HLG intermediate. FFmpeg's
decoder then puts them on the frames, the muxer writes the container's copy (MKV elements or MP4 boxes) and hevc_nvenc
the SEI messages. SVT-AV1 gets the same values as parameters and writes the metadata OBUs. av1_nvenc writes none."""
from __future__ import annotations

import json
import math
import shutil
import struct
import subprocess
import tempfile
from array import array
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from . import runtime

LUT_MIME = "application/x-cube"
LUT_NAME = "hdr2sdr.cube"
LUT_SIZE = 33
VCODECS = {"libsvtav1": "av1", "hevc_nvenc": "hevc"}          # encoders that put the metadata in the video stream
DEFAULT_CQ = {"libsvtav1": 18, "hevc_nvenc": 16}              # the tested qualities
P3_D65 = {"G": (.265, .690), "B": (.150, .060), "R": (.680, .320), "WP": (.3127, .3290)}
MIN_NITS = .005
NO_LUT_IN_MP4 = ("an SDR LUT needs an .mkv output: the LUT travels as a file attachment, which MP4 has no standard way to "
                 "carry (and a LUT in MP4 has never been tested on YouTube). Use .mkv, or --sdr-lut none for {name}")


@dataclass(frozen=True)
class HdrMetadata:
    """In nits. `peak`: peak of the mastering display; the display is P3-D65 with a 0.005 nit black."""
    peak: int
    max_cll: int
    max_fall: int

    def __post_init__(self):
        if not 1 <= self.peak <= 10000:
            raise ValueError(f"mastering peak {self.peak} is not 1-10000 nits")
        if not 0 <= self.max_fall <= self.max_cll <= 10000:
            raise ValueError(f"MaxCLL {self.max_cll} / MaxFALL {self.max_fall}: expected 0 <= MaxFALL <= MaxCLL <= 10000")

    @classmethod
    def parse(cls, s: str) -> "HdrMetadata":
        try:
            peak, cll, fall = (int(x) for x in s.split(","))
        except ValueError:
            raise ValueError(f"HDR metadata {s!r}: expected auto, none or PEAK,MAXCLL,MAXFALL in nits "
                             "(e.g. 1000,400,120)") from None
        return cls(peak, cll, fall)


# ---- the ffmpeg that can do it

def _lacks(ffmpeg: str, vcodec: str) -> list[str]:
    def names(what):
        r = subprocess.run([ffmpeg, "-hide_banner", what], capture_output=True, text=True).stdout
        return {ln.split()[1] for ln in r.splitlines() if len(ln.split()) > 1}
    return [x for x, have in ((vcodec, names("-encoders")), ("zscale", names("-filters")), ("libopus", names("-encoders")))
            if x not in have]


def _metadata_problem(ffmpeg: str, vcodec: str) -> str | None:
    """Encode a few small frames with metadata and look for it in the stream. An FFmpeg built against older NVENC
    headers than 13.0 (melty up to v0.1.3) has hevc_nvenc but silently writes none."""
    with tempfile.TemporaryDirectory() as t:
        src, dst = Path(t) / "src.mp4", Path(t) / "dst.mp4"
        md = HdrMetadata(1000, 400, 100)
        run = lambda *a: subprocess.run([ffmpeg, "-v", "error", *a], capture_output=True, text=True, check=True)  # noqa: E731
        try:
            run("-f", "lavfi", "-i", "color=gray:s=320x192:r=30,format=p010le,setparams=color_primaries=bt2020:"
                "color_trc=arib-std-b67:colorspace=bt2020nc:range=tv", "-frames:v", "3", "-vf",
                "format=" + _pix_fmt(vcodec), "-c:v", vcodec, str(src))
            add_metadata(src, md)
            run("-i", str(src), *encode_args(vcodec, 30, 30, "p1", md), str(dst))
            missing = {"light", "mastering"} - stream_metadata(dst, VCODECS[vcodec])
        except subprocess.CalledProcessError as e:
            return f"{vcodec} failed: {(e.stderr or '').strip().splitlines()[-1:] or e}"
    return f"its {vcodec} doesn't write HDR metadata into the video stream" if missing else None


def find_ffmpeg(vcodec: str, metadata: bool = True) -> str:
    """The runtime's ffmpeg if it can make the PQ file, else PATH's. melty's can since v0.2.0; v0.1.3's has no
    libsvtav1, and its hevc_nvenc writes no HDR metadata, so with it both encoders come from PATH's ffmpeg."""
    tried = []
    for f in dict.fromkeys((runtime.tool("ffmpeg"), "ffmpeg")):
        exe = shutil.which(f)
        missing = _lacks(exe, vcodec) if exe else []
        problem = ("not found" if not exe else f"no {', '.join(missing)}" if missing
                   else _metadata_problem(exe, vcodec) if metadata else None)
        if exe and not problem:
            return exe
        tried.append(f"{f}: {problem}")
    raise SystemExit(f"--transfer pq with {vcodec} needs an ffmpeg with {vcodec}, zscale and libopus"
                     + (" that writes HDR metadata" if metadata else "") + ".\n  " + "\n  ".join(tried)
                     + "\nPut one on PATH (most distributions' ffmpeg has them)"
                     + (", or use --vcodec hevc_nvenc" if vcodec != "hevc_nvenc" else ""))


def _pix_fmt(vcodec: str) -> str:
    return "yuv420p10le" if vcodec == "libsvtav1" else "p010le"


# ---- HDR-to-SDR LUT

def _pq_to_nits(v: float) -> float:
    p = v ** (32 / 2523)
    return 10000 * (max(p - 3424 / 4096, 0) / (2413 / 128 - 2392 / 128 * p)) ** (16384 / 2610)


def _tone(x: float) -> float:
    """Display light relative to 203 nits -> BT.709 signal (gamma 2.4): white lands on 239 of 255, then a smooth
    roll-off (slope 1 at the knee) to 255 at 1000 nits."""
    knee, white = .85, .97
    s, top = x ** (1 / 2.4) * white, (1000 / 203) ** (1 / 2.4) * white
    if s <= knee:
        return s
    t = min((s - knee) / (top - knee), 1)
    return knee + (1 - knee) * (1 - (1 - t) ** ((top - knee) / (1 - knee)))


def default_lut() -> str:
    """The tested .cube: PQ BT.2020 in, BT.709 gamma 2.4 out, 33 points, red fastest."""
    m = ((1.6605, -.5876, -.0728), (-.1246, 1.1329, -.0083), (-.0182, -.1006, 1.1187))
    lin = [_pq_to_nits(i / (LUT_SIZE - 1)) / 203 for i in range(LUT_SIZE)]
    out = ['TITLE "pymlt-gpu PQ2020 to 709"', f"LUT_3D_SIZE {LUT_SIZE}", "DOMAIN_MIN 0 0 0", "DOMAIN_MAX 1 1 1"]
    for b in lin:
        for g in lin:
            for r in lin:
                out.append("%.6f %.6f %.6f" % tuple(_tone(max(x * r + y * g + z * b, 0)) for x, y, z in m))
    return "\n".join(out) + "\n"


def lut_size(text: str) -> int:
    """Points per axis of a 3D .cube; ValueError if it isn't a complete one."""
    size, rows = None, 0
    for ln in text.splitlines():
        w = ln.split()
        if not w or w[0].startswith("#"):
            continue
        if w[0] == "LUT_3D_SIZE" and len(w) == 2 and w[1].isdigit():
            size = int(w[1])
        elif w[0][0] in "+-.0123456789":
            try:
                ok = len([float(x) for x in w]) == 3
            except ValueError:
                ok = False
            if not ok:
                raise ValueError(f"bad table line {ln!r}")
            rows += 1
    if not size:
        raise ValueError("no LUT_3D_SIZE (a 3D .cube is needed)")
    if rows != size ** 3:
        raise ValueError(f"{rows} table lines, expected {size}^3 = {size ** 3}")
    return size


def check_lut(lut: str | Path) -> int:
    """Size of the LUT an `sdr_lut` option names ("default" or a file); ValueError if it can't be used."""
    if lut == "default":
        return LUT_SIZE
    try:
        return lut_size(Path(lut).read_text(errors="replace"))
    except (OSError, ValueError) as e:
        raise ValueError(f"SDR LUT {lut}: {e}") from None


# ---- light levels

# HLG shown on a 1000-nit display (system gamma 1.2, applied by zimg) -> PQ
HLG_TO_PQ = "zscale=tin=arib-std-b67:pin=bt2020:{matrix}:t=smpte2084:p=bt2020:npl=1000"


def light_level(ffmpeg: str, src: Path, width: int, height: int) -> tuple[int, int, int]:
    """(MaxCLL, MaxFALL, key frames read) in nits of an HLG file shown on a 1000-nit display.

    Per key frame, scaled to fit 1920 without filtering: the brightest channel of every pixel in PQ. MaxCLL is the
    99.99th percentile of the brightest frame, so single noisy pixels don't set it; MaxFALL the highest frame mean."""
    k = min(1, 1920 / max(width, height))
    w, h = (max(2, round(x * k / 2) * 2) for x in (width, height))
    graph = (f"[0:v:0]scale={w}:{h}:flags=neighbor,format=gbrpf32le,"
             + HLG_TO_PQ.format(matrix="min=gbr:rin=pc:m=gbr:r=pc")
             + ",format=gbrp12le,extractplanes=g+b+r[g][b][r];[g][b]blend=all_mode=lighten[gb];"
             "[gb][r]blend=all_mode=lighten,format=gray12le[out]")
    cmd = [ffmpeg, "-v", "error", "-skip_frame", "nokey", "-i", str(src), "-filter_complex", graph, "-map", "[out]",
           "-fps_mode", "passthrough", "-f", "rawvideo", "-"]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE)
    nits = [_pq_to_nits(i / 4095) for i in range(4096)]
    cll = fall = 0.0
    n = 0
    while len(buf := p.stdout.read(w * h * 2)) == w * h * 2:
        c, f = frame_light(Counter(array("H", buf)), nits)
        cll, fall, n = max(cll, c), max(fall, f), n + 1
    if p.wait() or not n:
        raise SystemExit(f"could not measure the light level of {src}")
    return max(1, math.ceil(cll)), max(1, math.ceil(fall)), n


def frame_light(hist: dict[int, int], nits: list[float]) -> tuple[float, float]:
    """(99.99th percentile, mean) in nits of one frame's code histogram."""
    total = sum(hist.values())
    above, top = total * 1e-4, 0.0
    for code in sorted(hist, reverse=True):
        top = nits[code]
        above -= hist[code]
        if above < 0:
            break
    return top, sum(nits[c] * k for c, k in hist.items()) / total


def measure(ffmpeg: str, src: Path, width: int, height: int, log=print) -> HdrMetadata:
    cll, fall, n = light_level(ffmpeg, src, width, height)
    md = HdrMetadata(400 if cll <= 400 else 1000, cll, fall)
    log(f"light level on {n} key frames: MaxCLL {cll}, MaxFALL {fall} nits; mastering peak {md.peak}")
    return md


# ---- metadata: MP4 boxes in, AV1 OBUs / HEVC SEI out

def metadata_boxes(md: HdrMetadata) -> bytes:
    """`mdcv` (primaries G, B, R, white point, luminance in 0.0001 nit) + `clli`."""
    pts = b"".join(struct.pack(">HH", round(x * 50000), round(y * 50000)) for x, y in P3_D65.values())
    return (struct.pack(">I4s", 32, b"mdcv") + pts + struct.pack(">II", md.peak * 10000, round(MIN_NITS * 10000))
            + struct.pack(">I4sHH", 12, b"clli", md.max_cll, md.max_fall))


def _boxes(d: bytes, s: int, e: int):
    while s + 8 <= e:
        n, t = struct.unpack(">I4s", d[s:s + 8])
        if n < 8 or s + n > e:
            raise ValueError(f"bad {t!r} box at {s}")
        yield t, s, n
        s += n


SAMPLE_ENTRIES = (b"av01", b"hvc1", b"hev1")


def add_metadata(path: Path, md: HdrMetadata) -> None:
    """Write mdcv + clli into the video sample entry of an MP4, in place. The moov box must be the last one (as FFmpeg
    writes it without +faststart), so no chunk offset moves."""
    with open(path, "r+b") as f:
        f.seek(0, 2)
        size, pos, moov = f.tell(), 0, None
        while pos < size:
            f.seek(pos)
            h = f.read(16)
            n, t = struct.unpack(">I4s", h[:8])
            n = struct.unpack(">Q", h[8:16])[0] if n == 1 else n or size - pos
            if n < 8:
                raise ValueError(f"{path}: bad box at {pos}")
            if t == b"moov":
                moov = (pos, n)
            pos += n
        if moov is None or sum(moov) != size:
            raise ValueError(f"{path}: moov is not the last box")
        f.seek(moov[0])
        d = bytearray(f.read(moov[1]))

        def walk(s, e, want, parents):
            for t, p, n in _boxes(d, s, e):
                if t not in want[0]:
                    continue
                if len(want) == 1:
                    return parents + [p]
                got = walk(p + (16 if t == b"stsd" else 8), p + n, want[1:], parents + [p])
                if got:
                    return got
            return None
        chain = walk(0, len(d), [(b"moov",), (b"trak",), (b"mdia",), (b"minf",), (b"stbl",), (b"stsd",), SAMPLE_ENTRIES], [])
        if not chain:
            raise ValueError(f"{path}: no AV1 or HEVC video track")
        entry = chain[-1]
        end = entry + struct.unpack(">I", d[entry:entry + 4])[0]
        # 8 bytes of box header + 78 of VisualSampleEntry fields, then the child boxes
        if any(t in (b"mdcv", b"clli") for t, _, _ in _boxes(d, entry + 86, end)):
            raise ValueError(f"{path}: already has HDR metadata")
        add = metadata_boxes(md)
        d[end:end] = add
        for q in chain:
            d[q:q + 4] = struct.pack(">I", struct.unpack(">I", d[q:q + 4])[0] + len(add))
        f.seek(moov[0])
        f.write(d)


def av1_metadata_types(d: bytes) -> set[int]:
    """Types of the metadata OBUs in a low-overhead AV1 stream (1 = MaxCLL/MaxFALL, 2 = mastering display)."""
    def leb(i):
        v = n = 0
        while True:
            b = d[i]
            i += 1
            v |= (b & 127) << 7 * n
            n += 1
            if not b & 128:
                return v, i
    i, got = 0, set()
    while i < len(d):
        h = d[i]
        i += 2 if h & 4 else 1                  # extension byte
        n, i = leb(i) if h & 2 else (len(d) - i, i)
        if h >> 3 & 15 == 5 and n:
            got.add(leb(i)[0])
        i += n
    return got


def hevc_sei_types(d: bytes) -> set[int]:
    """Payload types of the prefix SEI messages in an Annex B HEVC stream (144 = MaxCLL/MaxFALL, 137 = mastering)."""
    got = set()
    for nal in d.split(b"\0\0\1")[1:]:
        if len(nal) < 4 or nal[0] >> 1 & 63 != 39:
            continue
        b = nal[2:].rstrip(b"\0").replace(b"\0\0\3", b"\0\0")
        i = 0
        while i < len(b) - 1:                   # the last byte is the RBSP stop bit
            v = [0, 0]
            for k in (0, 1):
                while i < len(b) and b[i] == 255:
                    v[k] += 255
                    i += 1
                if i >= len(b):
                    return got
                v[k] += b[i]
                i += 1
            got.add(v[0])
            i += v[1]
    return got


def stream_metadata(path: Path, codec: str) -> set[str]:
    """Which of {"mastering", "light"} the first packet of the video stream itself carries (not the container)."""
    fmt, parse, light, mastering = {"av1": ("obu", av1_metadata_types, 1, 2), "hevc": ("hevc", hevc_sei_types, 144, 137)}[codec]
    d = subprocess.run([runtime.tool("ffmpeg"), "-v", "error", "-i", str(path), "-map", "0:v:0", "-c", "copy", "-frames:v",
                        "1", "-f", fmt, "-"], capture_output=True, check=True).stdout
    t = parse(d)
    return {name for name, x in (("light", light), ("mastering", mastering)) if x in t}


# ---- the encode

def encode_args(vcodec: str, cq: int, gop: int, preset: str, md: HdrMetadata | None) -> list[str]:
    """Video filter + encoder options: HLG in, PQ BT.2020 out."""
    vf = ("format=gbrpf32le," + HLG_TO_PQ.format(matrix="min=bt2020nc:rin=tv:m=bt2020nc:r=tv")
          + f":dither=error_diffusion,format={_pix_fmt(vcodec)}")
    if vcodec == "libsvtav1":
        enc = ["libsvtav1", "-preset", "8", "-crf", str(cq)]
        if md:
            pts = "".join(f"{k}({x:g},{y:g})" for k, (x, y) in P3_D65.items())
            enc += ["-svtav1-params", f"mastering-display={pts}L({md.peak},{MIN_NITS:g}):content-light={md.max_cll},{md.max_fall}"]
    else:
        enc = [vcodec, "-preset", preset, "-tune", "hq", "-rc", "vbr", "-cq", str(cq), "-b:v", "0", "-profile:v", "main10"]
    return ["-vf", vf, "-c:v", *enc, "-g", str(gop), "-color_primaries", "bt2020", "-color_trc", "smpte2084",
            "-colorspace", "bt2020nc", "-color_range", "tv"]


def size(path: Path) -> tuple[int, int]:
    r = subprocess.run([runtime.tool("ffprobe"), "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height",
                        "-of", "json", str(path)], capture_output=True, text=True, check=True)
    s = json.loads(r.stdout)["streams"][0]
    return s["width"], s["height"]
