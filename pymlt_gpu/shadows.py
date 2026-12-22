"""Rounded corners and shadows on the GPU: in the render copy, a `qtcrop` + `dropshadow` pair becomes one
`movit.rounded_shadow` (melty v0.2.0 and later).

The pair runs on the CPU, so the 4K layer is read back from the GPU and uploaded again for every frame. The movit filter
draws the shadow of the rounded rectangle, not of the layer, so a pair is replaced only when both are the same: an
opaque source that fills the rectangle. Every other pair stays as it is and renders as before.
"""
from __future__ import annotations

import json
import subprocess
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path

from . import runtime

SERVICE = "movit.rounded_shadow"
OPAQUE = ("yuv4", "yuvj4", "nv12", "nv16", "nv24", "p010", "p016", "p210", "p410", "rgb24", "bgr24", "rgb48", "bgr48",
          "gbrp", "gray")
KEEP_OPAQUE = ("crop", "movit.lift_gamma_gain", "movit.saturation")   # filters that may come before the rectangle


def supported(d: Path) -> bool:
    return (runtime.metadata_dir(d) / "movit/filter_movit_rounded_shadow.yml").exists()


def _props(e: ET.Element) -> dict:
    return {p.get("name"): p.text or "" for p in e.findall("property")}


def _probe(path: Path) -> dict | None:
    """The first video stream's size, pixel format, SAR and rotation; None if ffprobe can't read the file."""
    r = subprocess.run([runtime.tool("ffprobe"), "-v", "error", "-select_streams", "v:0", "-show_entries",
                        "stream=width,height,pix_fmt,sample_aspect_ratio:stream_tags=alpha_mode,rotate:"
                        "stream_side_data=rotation", "-of", "json", str(path)], capture_output=True, text=True)
    try:
        return json.loads(r.stdout)["streams"][0]
    except (ValueError, KeyError, IndexError):
        return None


def _static_rect(s: str) -> tuple[float, float, float, float] | None:
    """x y w h of a constant, opaque rectangle in pixels; None for keyframes, percentages or an opacity."""
    try:
        v = [float(x) for x in s.replace("/", " ").replace(":", " ").replace("x", " ").split()]
    except ValueError:
        return None
    if len(v) not in (4, 5) or v[4:] not in ([], [1.0]) or v[2] <= 0 or v[3] <= 0:
        return None
    return v[0], v[1], v[2], v[3]


def _reason(producer: dict, before: list[dict], crop: dict, shadow: dict, spans: set, root: Path, probe) -> str | None:
    """Why this pair must stay on the CPU, or None if the GPU filter draws the same."""
    if any(f.get("disable", "0") != "0" for f in (*before, crop, shadow)):
        return "a disabled filter"
    if len(spans) != 1:
        return "filters with different in/out points"
    if crop.get("circle", "0") != "0" or crop.get("color", "#00000000") != "#00000000":
        return "a circle or a coloured background"
    rect = _static_rect(crop.get("rect", ""))
    if rect is None:
        return "an animated, relative or translucent rectangle"
    if not before or before[-1].get("mlt_service") != "movit.rect" or _static_rect(before[-1].get("rect", "")) != rect:
        return "no movit.rect with the same rectangle right before it"
    if any(f.get("mlt_service") not in KEEP_OPAQUE for f in before[:-1]):
        return "another filter before the rectangle"
    svc = producer.get("mlt_service", "")
    if not (svc.startswith("avformat") or svc in ("qimage", "pixbuf")):
        return "a source that is not a media file"
    path = Path(producer.get("resource", ""))
    info = probe(path if path.is_absolute() else root / path)
    if info is None:
        return "a source ffprobe can't read"
    if not info.get("pix_fmt", "").startswith(OPAQUE) or info.get("tags", {}).get("alpha_mode", "0") != "0":
        return "a source with transparency"
    if (info.get("sample_aspect_ratio", "1:1") not in ("1:1", "0:1", "N/A") or info.get("tags", {}).get("rotate")
            or any(s.get("rotation") for s in info.get("side_data_list", []))):
        return "a rotated source or non-square pixels"
    w, h = info["width"], info["height"]
    for f in before[:-1]:
        if f["mlt_service"] == "crop":
            if any(f.get(k, "0") != "0" for k in ("center", "use_profile", "center_bias")):
                return "an automatic crop"
            try:
                w -= int(f.get("left", 0)) + int(f.get("right", 0))
                h -= int(f.get("top", 0)) + int(f.get("bottom", 0))
            except ValueError:
                return "an animated crop"
    if w <= 0 or h <= 0:
        return "an empty crop"
    if before[-1].get("distort", "0") != "1":
        scale = min(rect[2] / w, rect[3] / h)
        if rect[2] - w * scale > 1 or rect[3] - h * scale > 1:
            return "a source that doesn't fill the rectangle"
    return None


def to_gpu(tree_root: ET.Element, log=print, probe=None) -> int:
    """Replace the pairs under `tree_root` (a render copy) and log how many were, and why the others weren't."""
    root = Path(tree_root.get("root") or ".")
    probe = probe or _probe
    cache: dict[Path, dict | None] = {}

    def probed(path):
        if path not in cache:
            cache[path] = probe(path)
        return cache[path]

    done, kept = 0, Counter()
    for p in tree_root.iter():
        if p.tag not in ("producer", "chain"):
            continue
        filters = p.findall("filter")
        services = [_props(f).get("mlt_service") for f in filters]
        for i in range(len(filters) - 1):
            if services[i:i + 2] != ["qtcrop", "dropshadow"]:
                continue
            props = [_props(f) for f in filters[:i + 2]]
            spans = {(f.get("in") or q.get("in"), f.get("out") or q.get("out")) for f, q in zip(filters, props)}
            crop, shadow = props[i], props[i + 1]
            why = _reason(_props(p), props[:i], crop, shadow, spans, root, probed)
            if why:
                kept[why] += 1
                continue
            new = {"rect": crop["rect"], "radius": crop.get("radius", "0"),
                   "shadow_color": shadow.get("color", "#b4636363"), "shadow_radius": shadow.get("radius", "1"),
                   "shadow_x": shadow.get("x", "8"), "shadow_y": shadow.get("y", "8"),
                   **{k: crop[k] for k in ("in", "out") if k in crop}, "mlt_service": SERVICE}
            for q in filters[i].findall("property"):
                filters[i].remove(q)
            for k, v in new.items():
                ET.SubElement(filters[i], "property", name=k).text = v
            p.remove(filters[i + 1])
            done += 1
    if done:
        log(f"rounded corners + shadow on the GPU: {done} layer(s)")
    for why, n in kept.items():
        log(f"rounded corners + shadow on the CPU: {n} layer(s), {why}")
    return done
