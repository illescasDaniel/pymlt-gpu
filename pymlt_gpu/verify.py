"""Checks on a rendered file that project validation can't do: HDR signalling, frame count, loudness, audio/picture
sync against a source, and colour against a reference frame."""
from __future__ import annotations

import json
import struct
import subprocess
from pathlib import Path

from . import runtime

TONEMAP = ("setparams=color_primaries=bt2020:color_trc=arib-std-b67:colorspace=bt2020nc:range=tv,"
           "zscale=t=linear:npl=203,format=gbrpf32le,zscale=p=bt709,tonemap=hable,"
           "zscale=t=bt709:m=bt709:r=tv,format=yuv420p")


def probe(path: Path) -> dict:
    r = subprocess.run([runtime.tool("ffprobe"), "-v", "error", "-count_packets", "-show_entries",
                        "stream=codec_type,codec_name,pix_fmt,width,height,r_frame_rate,color_space,color_transfer,"
                        "color_primaries,color_range,nb_read_packets,sample_rate,channels", "-of", "json", str(path)],
                       capture_output=True, text=True, check=True)
    return json.loads(r.stdout)


def colr_box(path: Path) -> dict | None:
    """The MP4 'colr' (nclx) box of the first video sample entry: what players use to detect HDR."""
    data = path.read_bytes()[:64 << 20] if path.stat().st_size < (64 << 20) else _moov(path)
    i = data.find(b"colrnclx")
    if i < 0:
        return None
    p, t, m, full = struct.unpack(">HHHB", data[i + 8:i + 15])
    return {"primaries": p, "transfer": t, "matrix": m, "full_range": bool(full >> 7)}


def _moov(path: Path) -> bytes:
    with open(path, "rb") as f:
        while True:
            h = f.read(8)
            if len(h) < 8:
                return b""
            size, typ = struct.unpack(">I4s", h)
            if size == 1:
                size = struct.unpack(">Q", f.read(8))[0] - 8
            if typ == b"moov":
                return f.read(size - 8)
            f.seek(size - 8, 1)


def check_tags(path: Path, frames: int | None = None, hlg: bool = True) -> list[str]:
    """Problems found (empty list = OK)."""
    info = probe(path)
    v = next((s for s in info["streams"] if s["codec_type"] == "video"), None)
    probs = []
    if v is None:
        return ["no video stream"]
    if "10" not in v.get("pix_fmt", ""):
        probs.append(f"pix_fmt {v.get('pix_fmt')} is not 10-bit")
    if hlg:
        for k, want in (("color_primaries", "bt2020"), ("color_transfer", "arib-std-b67"), ("color_space", "bt2020nc")):
            if v.get(k) != want:
                probs.append(f"{k} {v.get(k)} != {want}")
        c = colr_box(path)
        if c is None:
            probs.append("no colr nclx box (players won't detect HDR)")
        elif (c["primaries"], c["transfer"], c["matrix"]) != (9, 18, 9):
            probs.append(f"colr box {c} != primaries 9 / transfer 18 (HLG) / matrix 9")
    if frames is not None and int(v.get("nb_read_packets", -1)) != frames:
        probs.append(f"{v.get('nb_read_packets')} frames != {frames}")
    return probs


def _pcm(path: Path, ss: float = 0.0, t: float | None = None, sr: int = 8000):
    import numpy as np
    cmd = [runtime.tool("ffmpeg"), "-v", "error", "-ss", str(ss), "-i", str(path)] + (["-t", str(t)] if t else []) + \
          ["-map", "0:a:0", "-ac", "1", "-ar", str(sr), "-f", "f32le", "-"]
    return np.frombuffer(subprocess.run(cmd, check=True, capture_output=True).stdout, np.float32)


def audio_source_time(source: Path, render: Path, t: float, dur: float = 2.0, sr: int = 8000) -> tuple[float, float]:
    """Where in `source` the render's audio at `t` (dur seconds) comes from: (source time, normalised correlation).
    For a cut placed at timeline `start` with source in-point `src_in`, expect src_in + (t - start)."""
    import numpy as np
    src, seg = _pcm(source, sr=sr), _pcm(render, t, dur, sr)
    n = len(src) + len(seg)
    c = np.fft.irfft(np.fft.rfft(src, n) * np.conj(np.fft.rfft(seg, n)), n)[: len(src) - len(seg)]
    k = int(np.argmax(c))
    norm = c[k] / (np.linalg.norm(seg) * np.linalg.norm(src[k:k + len(seg)]) + 1e-9)
    return k / sr, float(norm)


def _gray(path: Path, t: float, n: int, crop: str):
    import numpy as np
    raw = subprocess.run([runtime.tool("ffmpeg"), "-v", "error", "-ss", f"{t:.4f}", "-i", str(path), "-frames:v", str(n),
                          "-vf", f"crop={crop},format=gray16le", "-f", "rawvideo", "-"], check=True,
                         capture_output=True).stdout
    w, h = (int(v) for v in crop.split(":")[:2])
    return np.frombuffer(raw, np.uint16).astype(np.float32).reshape(-1, h, w)


def picture_offset(source: Path, render: Path, render_t: float, source_t: float, fps: float = 60000 / 1001,
                   box: tuple[int, int, int, int] = (1700, 700, 400, 400), dx: int = 0, search: int = 6) -> int:
    """Which source frame (offset in frames from source_t) best matches the render frame at render_t.
    box = (x, y, w, h) in the source; dx = how far left the layer sits in the render. 0 = in sync."""
    import numpy as np
    x, y, w, h = box
    r = _gray(render, render_t, 1, f"{w}:{h}:{x - dx}:{y}")[0]
    s = _gray(source, source_t - search / fps, 2 * search + 1, f"{w}:{h}:{x}:{y}")
    z = lambda a: (a - a.mean()) / (a.std() + 1e-6)
    scores = [-float(np.mean(np.abs(z(f) - z(r)))) for f in s]
    return int(np.argmax(scores)) - search


def mean_rgb(path: Path, t: float, box: tuple[int, int, int, int]) -> tuple[float, float, float]:
    """Mean 10-bit RGB code values of a region at time t (for comparing colour against a reference)."""
    import numpy as np
    x, y, w, h = box
    raw = subprocess.run([runtime.tool("ffmpeg"), "-v", "error", "-ss", str(t), "-i", str(path), "-frames:v", "1", "-vf",
                          f"crop={w}:{h}:{x}:{y},scale=1:1:flags=area,format=rgb48le", "-f", "rawvideo", "-"],
                         check=True, capture_output=True).stdout
    v = np.frombuffer(raw, np.uint16).astype(np.float64) / 64
    return tuple(round(float(c), 1) for c in v[:3])


def side_by_side(paths: list[Path], t: float, out: Path, width: int = 960, hlg: bool = True) -> Path:
    """Tone-mapped (if HLG) frames at t from each file, side by side, labelled, as a PNG."""
    ins, fl = [], []
    for i, p in enumerate(paths):
        ins += ["-ss", str(t), "-i", str(p)]
        fl.append(f"[{i}:v]{TONEMAP + ',' if hlg else ''}scale={width}:-2,"
                  f"drawtext=text='{Path(p).name}':fontcolor=white:fontsize=22:box=1:boxcolor=black[v{i}]")
    graph = ";".join(fl) + ";" + "".join(f"[v{i}]" for i in range(len(paths))) + f"hstack={len(paths)}" \
        if len(paths) > 1 else ";".join(fl).replace("[v0]", "")
    subprocess.run([runtime.tool("ffmpeg"), "-v", "error", "-y", *ins, "-frames:v", "1", "-filter_complex", graph, str(out)], check=True)
    return out
