"""MLT filters that work in Shotcut's "Linear 10-bit GPU/CPU" mode, with keyframe helpers.

Keyframes are (frame, value) pairs, frames relative to the clip's first frame. movit filters run on the GPU; qtcrop,
dropshadow, volume and rnnoise run on the CPU between GPU stages.

Colour note: movit has no HLG curve. Its "linear" domain is the Rec.709 curve, so grade numbers from other tools
(Lumetri, Resolve) don't transfer; fit them against a reference instead (README, "Matching a look").
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Sequence


@dataclass
class Filter:
    service: str
    props: dict


Keys = Sequence[tuple[int, object]]


def anim(keys: Keys) -> str:
    """[(frame, value)] -> MLT animation string with linear interpolation."""
    return ";".join(f"{f}={v}" for f, v in keys)


def _rect(x, y, w, h, o=1.0) -> str:
    return f"{x:g} {y:g} {w:g} {h:g} {o:g}"


def rect(x: float, y: float, w: float, h: float, opacity: float = 1.0, distort: bool = False) -> Filter:
    """Size and position on the GPU (Shotcut "Size, Position & Rotate" in GPU mode). Keeps aspect unless distort."""
    return Filter("movit.rect", {"rect": _rect(x, y, w, h, opacity), "fill": "1", "distort": "1" if distort else "0"})


def rect_keys(keys: Sequence[tuple[int, tuple[float, float, float, float]]], distort: bool = False) -> Filter:
    """Animated rect: [(frame, (x, y, w, h))], e.g. a slide."""
    return Filter("movit.rect", {"rect": anim([(f, _rect(*r)) for f, r in keys]), "fill": "1",
                                 "distort": "1" if distort else "0"})


def opacity(value: float | Keys) -> Filter:
    v = anim(value) if isinstance(value, (list, tuple)) else f"{value:g}"
    return Filter("movit.opacity", {"opacity": v})


def opacity_fade(n: int, fade: int) -> Filter:
    """Fade in over `fade` frames, hold, fade out over the last `fade` frames of an n-frame clip."""
    return opacity([(0, 0), (fade, 1), (n - 1 - fade, 1), (n - 1, 0)])


def lift_gamma_gain(lift: float | Sequence[float] = 0.0, gamma: float | Sequence[float] = 1.0,
                    gain: float | Sequence[float] = 1.0) -> Filter:
    """movit.lift_gamma_gain, per channel or shared. Negative lift renders fine (MLT's metadata minimum 0 is a UI hint)."""
    def rgb(name, v):
        v = [v] * 3 if isinstance(v, (int, float)) else list(v)
        return {f"{name}_{c}": f"{x:.4f}" for c, x in zip("rgb", v)}
    return Filter("movit.lift_gamma_gain", {**rgb("lift", lift), **rgb("gamma", gamma), **rgb("gain", gain)})


def saturation(value: float) -> Filter:
    return Filter("movit.saturation", {"saturation": f"{value:.4f}"})


def graphics_white(gain: float = 0.587) -> Filter:
    """For sRGB graphics (PNG titles) in an HLG project: movit maps sRGB white near HLG peak (10-bit code ~919);
    this gain puts it at BT.2408 reference white (~718), where other HLG editors put it."""
    return lift_gamma_gain(gain=gain)


def crop(left: int = 0, right: int = 0, top: int = 0, bottom: int = 0) -> Filter:
    return Filter("crop", {"left": str(left), "right": str(right), "top": str(top), "bottom": str(bottom)})


def rounded_corners(x: float, y: float, w: float, h: float, radius_px: float) -> Filter:
    """CPU qtcrop with rounded corners for a layer placed at rect (x, y, w, h)."""
    return Filter("qtcrop", {"rect": _rect(x, y, w, h), "radius": f"{radius_px / min(w, h):.4f}", "color": "#00000000"})


def drop_shadow(color: str = "#8c000000", radius: float = 45, x: float = 0, y: float = 24) -> Filter:
    return Filter("dropshadow", {"color": color, "radius": f"{radius:g}", "x": f"{x:g}", "y": f"{y:g}"})


def volume(level_db: float | Keys) -> Filter:
    """Gain in dB, or keyframed [(frame, dB)]."""
    v = anim(level_db) if isinstance(level_db, (list, tuple)) else f"{level_db:g}"
    return Filter("volume", {"level": v})


def rnnoise(mix: float = 0.3) -> Filter:
    """Shotcut's "Reduce Noise: Audio". Delays its output by 2 frames at 59.94 fps: Project.voice_track compensates.
    (ffmpeg's afftdn/anlmdn fail inside MLT with "Unexpected return format".)"""
    return Filter("rnnoise", {"mix": f"{mix:g}"})


def chain(*groups: Iterable[Filter]) -> list[Filter]:
    return [f for g in groups for f in g]
