"""Checks on a rendered file that project validation can't do: HDR signalling and metadata, the attached SDR LUT, frame
count, audio length, loudness, audio/picture sync against a source, and colour against a reference frame."""
from __future__ import annotations

import json
import struct
import subprocess
import tempfile
from pathlib import Path

from . import hdr10, runtime

TONEMAP = ("setparams=color_primaries=bt2020:color_trc={trc}:colorspace=bt2020nc:range=tv,"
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


TRANSFERS = {"hlg": ("arib-std-b67", 18), "pq": ("smpte2084", 16)}


def check_tags(path: Path, frames: int | None = None, hlg: bool = True, transfer: str | None = None) -> list[str]:
    """Problems found (empty list = OK). transfer: "hlg", "pq" or "sdr"; None = from `hlg`."""
    transfer = transfer or ("hlg" if hlg else "sdr")
    info = probe(path)
    v = next((s for s in info["streams"] if s["codec_type"] == "video"), None)
    probs = []
    if v is None:
        return ["no video stream"]
    if "10" not in v.get("pix_fmt", ""):
        probs.append(f"pix_fmt {v.get('pix_fmt')} is not 10-bit")
    if transfer in TRANSFERS:
        trc, code = TRANSFERS[transfer]
        for k, want in (("color_primaries", "bt2020"), ("color_transfer", trc), ("color_space", "bt2020nc")):
            if v.get(k) != want:
                probs.append(f"{k} {v.get(k)} != {want}")
        if not is_matroska(path):          # Matroska has its own colour elements, which ffprobe reads above
            c = colr_box(path)
            if c is None:
                probs.append("no colr nclx box (players won't detect HDR)")
            elif (c["primaries"], c["transfer"], c["matrix"]) != (9, code, 9):
                probs.append(f"colr box {c} != primaries 9 / transfer {code} ({transfer.upper()}) / matrix 9")
    if frames is not None and int(v.get("nb_read_packets", -1)) != frames:
        probs.append(f"{v.get('nb_read_packets')} frames != {frames}")
    return probs


def _streams(path: Path) -> list[dict]:
    r = subprocess.run([runtime.tool("ffprobe"), "-v", "error", "-show_streams", "-of", "json", str(path)],
                       capture_output=True, text=True, check=True)
    return json.loads(r.stdout)["streams"]


def is_matroska(path: Path) -> bool:
    with open(path, "rb") as f:
        return f.read(4) == b"\x1a\x45\xdf\xa3"


def _attachment(path: Path, index: int) -> str:
    with tempfile.TemporaryDirectory() as t:
        dst = Path(t) / "lut"
        # ffmpeg dumps the attachment while opening the input, then exits with an error: there is no output file
        subprocess.run([runtime.tool("ffmpeg"), "-v", "error", f"-dump_attachment:{index}", str(dst), "-i", str(path)],
                       capture_output=True)
        return dst.read_text(errors="replace") if dst.exists() else ""


def check_hdr10(path: Path, lut: bool = False, metadata: bool = True) -> tuple[str, list[str]]:
    """(what was found, problems) of a PQ file: ST 2086 + MaxCLL/MaxFALL in the container and in the video stream, and
    the attached SDR LUT (checked if there is one; `lut=True` also fails without one)."""
    streams = _streams(path)
    v = next((s for s in streams if s["codec_type"] == "video"), None)
    if v is None:
        return "no video", []              # check_tags reports it
    found, probs = [], []
    side = {s["side_data_type"]: s for s in v.get("side_data_list", [])}     # ffprobe: the container's copy only
    mdcv, clli = side.get("Mastering display metadata"), side.get("Content light level metadata")
    if mdcv:
        a, b = mdcv["max_luminance"].split("/")
        found.append(f"mastering peak {int(a) / int(b):g} nits")
    if clli:
        found.append(f"MaxCLL {clli['max_content']}, MaxFALL {clli['max_average']}")
    if metadata:
        if not mdcv:
            probs.append("no mastering display metadata in the container")
        if not clli or not clli["max_content"]:
            probs.append("no MaxCLL/MaxFALL in the container")
        if v["codec_name"] not in ("av1", "hevc"):
            probs.append(f"can't read HDR metadata from a {v['codec_name']} stream")
        else:
            missing = {"mastering", "light"} - hdr10.stream_metadata(path, v["codec_name"])
            if missing:
                probs.append(f"HDR metadata missing in the video stream: {', '.join(sorted(missing))}")
            else:
                found.append("metadata in container and video stream" if mdcv and clli else "metadata in video stream")
    cubes = [s for s in streams if s["codec_type"] == "attachment" and s.get("tags", {}).get("mimetype") == hdr10.LUT_MIME]
    if cubes:
        try:
            n = hdr10.lut_size(_attachment(path, cubes[0]["index"]))
            found.append(f"SDR LUT {cubes[0]['tags'].get('filename')} ({n} points)")
        except ValueError as e:
            probs.append(f"attached SDR LUT is broken: {e}")
    elif lut:
        probs.append(f"no {hdr10.LUT_MIME} attachment (SDR LUT)")
    else:
        found.append("no SDR LUT")
    return "; ".join(found), probs


def check_audio(path: Path, tolerance: float = 0.25) -> list[str]:
    """The first audio stream exists and is as long as the video."""
    def length(sel):
        r = subprocess.run([runtime.tool("ffprobe"), "-v", "error", "-select_streams", sel, "-show_entries",
                            "packet=duration_time", "-of", "json", str(path)], capture_output=True, text=True, check=True)
        p = json.loads(r.stdout).get("packets", [])
        return sum(float(x.get("duration_time", 0)) for x in p) if p else None
    a, v = length("a:0"), length("v:0")
    if a is None:
        return ["no audio stream"]
    if a and v and abs(a - v) > tolerance:
        return [f"audio is {a:.2f}s, video {v:.2f}s"]
    return []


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
    """Tone-mapped (if HDR; HLG unless the file is tagged PQ) frames at t from each file, side by side, labelled, as a PNG."""
    ins, fl = [], []
    for i, p in enumerate(paths):
        ins += ["-ss", str(t), "-i", str(p)]
        trc = next((s.get("color_transfer") for s in _streams(p) if s["codec_type"] == "video"), None) if hlg else None
        tm = TONEMAP.format(trc="smpte2084" if trc == "smpte2084" else "arib-std-b67") + "," if hlg else ""
        fl.append(f"[{i}:v]{tm}scale={width}:-2,"
                  f"drawtext=text='{Path(p).name}':fontcolor=white:fontsize=22:box=1:boxcolor=black[v{i}]")
    graph = ";".join(fl) + ";" + "".join(f"[v{i}]" for i in range(len(paths))) + f"hstack={len(paths)}" \
        if len(paths) > 1 else ";".join(fl).replace("[v0]", "")
    subprocess.run([runtime.tool("ffmpeg"), "-v", "error", "-y", *ins, "-frames:v", "1", "-filter_complex", graph, str(out)], check=True)
    return out
