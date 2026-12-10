"""Build Shotcut/MLT XML projects for HLG (or SDR) GPU rendering, with the known pitfalls handled.

    from shotcut_hdr import Project, filters as F

    p = Project()                                    # 3840x2160, 59.94 fps, BT.2020 HLG, Linear 10-bit GPU/CPU
    cam = p.video_track("camera")
    cam.add("cam.mov", start=0, duration=12.5, src_in=3.2, filters=[F.rect(0, 0, 3840, 2160)])
    p.video_track("titles").add("title.png", start=1.5, duration=4, image=True,
                                filters=[F.graphics_white(), F.opacity_fade(p.frames(4), p.frames(0.3))])
    p.voice_track("voice", [VoiceCut("cam.mov", start=0, end=12.5, src_in=3.2)], denoise=0.3)
    p.save("edit.mlt")

What the writer does for you (each one cost a broken render to find, see the README):
- producers start at in=0 and the cut lives only on the playlist entry (otherwise MLT applies the in-point twice);
- avformat producers get length/eof=pause/seekable/shotcut:skipConvert (otherwise GPU composites render black);
- Shotcut's track layout: the bottom track's movit.overlay disabled, higher tracks composite onto track 1, one `mix`
  transition per track;
- audio-only tracks are hidden from video and audio-only producers drop their video stream;
- the voice helper compensates rnnoise's 2-frame latency and builds constant-power crossfades on alternating tracks.
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Sequence
from xml.sax.saxutils import escape

from .filters import Filter, rnnoise, volume

MLT_VERSION = "7.43.0"
RNNOISE_LATENCY_FRAMES = 2   # measured on MLT 7.43 at 59.94 fps (33 ms)


@dataclass
class _Entry:
    start: int          # timeline frame
    producer: str
    a: int              # first source frame (inclusive)
    b: int              # last source frame (inclusive)


@dataclass
class Track:
    name: str
    kind: str           # "video" or "audio"
    project: "Project"
    entries: list[_Entry] = field(default_factory=list)

    def add(self, path: str | Path, start: float, duration: float, src_in: float = 0.0, filters: Sequence[Filter] = (),
            image: bool = False, audio: bool | None = None, video: bool | None = None) -> str:
        """Place `path` at `start` seconds for `duration` seconds, reading from `src_in` seconds of the source."""
        f = self.project.frames
        return self.add_frames(path, f(start), f(start + duration) - f(start), 0 if image else f(src_in), filters,
                               image=image, audio=audio, video=video)

    def add_frames(self, path: str | Path, start: int, n: int, src_in: int = 0, filters: Sequence[Filter] = (),
                   image: bool = False, audio: bool | None = None, video: bool | None = None) -> str:
        """Same as add() in frames. Returns the producer id."""
        if n <= 0:
            raise ValueError(f"{path}: duration must be > 0 frames")
        if audio is None:
            audio = self.kind == "audio"
        if video is None:
            video = self.kind == "video"
        pid = self.project._new_producer(Path(path), src_in, n, filters, image, audio, video)
        self.entries.append(_Entry(start, pid, src_in, src_in + n - 1))
        return pid


@dataclass
class VoiceCut:
    """One cut of a voice/camera source on the timeline: [start, end) seconds, reading from src_in seconds."""
    path: str | Path
    start: float
    end: float
    src_in: float


class Project:
    def __init__(self, width: int = 3840, height: int = 2160, fps: tuple[int, int] = (60000, 1001), hlg: bool = True,
                 processing_mode: str = "Linear10GpuCpu", title: str = "shotcut-hdr project"):
        self.width, self.height, self.fps, self.hlg = width, height, fps, hlg
        self.processing_mode, self.title = processing_mode, title
        self.tracks: list[Track] = []
        self._producers: list[tuple[str, dict, list[Filter], int, int]] = []
        self.gain_db = 0.0

    # ---- time
    def frames(self, seconds: float) -> int:
        return round(seconds * self.fps[0] / self.fps[1])

    def seconds(self, frames: int) -> float:
        return frames * self.fps[1] / self.fps[0]

    # ---- tracks
    def video_track(self, name: str) -> Track:
        """Tracks composite in creation order: the first video track is the bottom layer."""
        return self._track(name, "video")

    def audio_track(self, name: str) -> Track:
        return self._track(name, "audio")

    def _track(self, name, kind):
        if any(t.name == name for t in self.tracks):
            raise ValueError(f"track {name!r} exists")
        t = Track(name, kind, self)
        self.tracks.append(t)
        return t

    def voice_track(self, name: str, cuts: list[VoiceCut], denoise: float | None = 0.3, crossfade: int = 4,
                    fade_in: int = 4, fade_out: int = 8, extra: Sequence[Filter] = ()) -> tuple[Track, Track]:
        """Voice from camera files with constant-power crossfades on every cut.

        Cuts alternate between two audio tracks (<name>-a, <name>-b) and overlap crossfade/2 frames on each side of a
        cut (the sources need that much handle). `denoise` is rnnoise's mix (Shotcut "Reduce Noise: Audio"); its
        2-frame output latency is compensated by starting each clip earlier on the timeline (same source in-point)."""
        ta, tb = self.audio_track(f"{name}-a"), self.audio_track(f"{name}-b")
        lat = RNNOISE_LATENCY_FRAMES if denoise else 0
        f = self.frames
        for i, c in enumerate(cuts):
            s, e = f(c.start), f(c.end)
            pre = 0 if i == 0 else crossfade // 2
            post = 0 if i == len(cuts) - 1 else crossfade // 2
            f0, n = s - pre, (e + post) - (s - pre)
            shift = min(lat, f0)           # the first clip can't start before 0: it reads later instead
            f0, n, skip = f0 - shift, n + shift, lat - shift
            fin = fade_in if i == 0 else crossfade
            fout = fade_out if i == len(cuts) - 1 else crossfade
            keys = ([(0, -60.0)] if shift else []) + [(shift + k, cp_db(k, fin, True)) for k in range(fin + 1)]
            keys += [(n - 1 - fout + k, cp_db(k, fout, False)) for k in range(fout + 1)]
            fx = ([rnnoise(denoise)] if denoise else []) + list(extra) + [volume(keys)]
            src = f(c.src_in) - pre + skip
            if src < 0:
                raise ValueError(f"cut {i}: needs {-src} frames of source before src_in")
            (ta if i % 2 == 0 else tb).add_frames(c.path, f0, n, src, fx, audio=True, video=False)
        return ta, tb

    # ---- producers
    def _new_producer(self, path: Path, a: int, n: int, filters, image, audio, video) -> str:
        pid = f"p{len(self._producers) + 1}"
        props = {"resource": str(path), "mlt_service": "qimage" if image else "avformat-novalidate"}
        if image:
            props.update({"length": str(n + 1), "ttl": "1"})
        else:   # as Shotcut writes them; without these, GPU compositing over the black track renders black
            props.update({"length": "999999", "eof": "pause", "seekable": "1", "shotcut:skipConvert": "1"})
        if not audio:
            props["audio_index"] = "-1"
        if not video:
            props["video_index"] = "-1"
        self._producers.append((pid, props, list(filters), a, a + n - 1))
        return pid

    # ---- output
    def length(self) -> int:
        ends = [e.start + (e.b - e.a + 1) for t in self.tracks for e in t.entries]
        if not ends:
            raise ValueError("empty project")
        return max(ends)

    def to_xml(self) -> str:
        W, H, (fn, fd) = self.width, self.height, self.fps
        NT = self.length()
        g = math.gcd(W, H)
        x = ['<?xml version="1.0" encoding="utf-8"?>',
             f'<mlt LC_NUMERIC="C" version="{MLT_VERSION}" title="{escape(self.title)}" producer="main_bin">',
             f'  <profile description="{W}x{H} {fn}/{fd}{" HLG" if self.hlg else ""}" width="{W}" height="{H}" '
             f'progressive="1" sample_aspect_num="1" sample_aspect_den="1" display_aspect_num="{W // g}" '
             f'display_aspect_den="{H // g}" frame_rate_num="{fn}" frame_rate_den="{fd}" '
             f'colorspace="{2020 if self.hlg else 709}"/>',
             '  <playlist id="main_bin"><property name="xml_retain">1</property></playlist>',
             f'  <producer id="black" in="0" out="{NT - 1}"><property name="length">{NT}</property>'
             '<property name="resource">0</property><property name="mlt_service">color</property>'
             '<property name="mlt_image_format">rgba</property><property name="set.test_audio">0</property></producer>',
             f'  <playlist id="background"><entry producer="black" in="0" out="{NT - 1}"/></playlist>']
        for pid, props, fx, a, b in self._producers:
            # in="0": the cut lives on the playlist entry only. A producer in= equal to the cut start makes MLT
            # apply the in-point twice.
            x.append(f'  <producer id="{pid}" in="0" out="{b}">')
            for k, v in props.items():
                x.append(f'    <property name="{k}">{escape(v)}</property>')
            for j, flt in enumerate(fx):
                x.append(f'    <filter id="{pid}f{j}">')
                for k, v in {**flt.props, "in": str(a), "out": str(b), "mlt_service": flt.service}.items():
                    x.append(f'      <property name="{k}">{escape(str(v))}</property>')
                x.append('    </filter>')
            x.append('  </producer>')
        for t in self.tracks:
            x.append(f'  <playlist id="pl-{t.name}"><property name="shotcut:name">{escape(t.name)}</property>'
                     + ('<property name="shotcut:audio">1</property>' if t.kind == "audio" else ''))
            pos = 0
            for e in sorted(t.entries, key=lambda e: e.start):
                if e.start < pos:
                    raise ValueError(f"overlap on track {t.name!r} at frame {e.start} (ends at {pos})")
                if e.start > pos:
                    x.append(f'    <blank length="{e.start - pos}"/>')
                x.append(f'    <entry producer="{e.producer}" in="{e.a}" out="{e.b}"/>')
                pos = e.start + (e.b - e.a + 1)
            x.append('  </playlist>')
        x.append(f'  <tractor id="tractor0" in="0" out="{NT - 1}">')
        props = {"shotcut": "1", "shotcut:projectAudioChannels": "2", "shotcut:processingMode": self.processing_mode}
        if self.hlg:
            props["shotcut:colorTransfer"] = "arib-std-b67"
        for k, v in props.items():
            x.append(f'    <property name="{k}">{v}</property>')
        x.append('    <track producer="background"/>')
        for t in self.tracks:
            x.append(f'    <track producer="pl-{t.name}"' + (' hide="video"' if t.kind == "audio" else '') + '/>')
        first_video = True
        for i, t in enumerate(self.tracks, 1):
            x.append(f'    <transition><property name="a_track">0</property><property name="b_track">{i}</property>'
                     '<property name="mlt_service">mix</property><property name="always_active">1</property>'
                     '<property name="sum">1</property></transition>')
            if t.kind == "video":
                # Shotcut's layout: the bottom video track's composite is disabled, higher ones composite onto 1.
                a, dis = (0, 1) if first_video else (1, 0)
                if first_video and i != 1:
                    raise ValueError("create the bottom video track first (before any audio track)")
                first_video = False
                x.append(f'    <transition><property name="a_track">{a}</property><property name="b_track">{i}</property>'
                         f'<property name="mlt_service">movit.overlay</property><property name="disable">{dis}</property>'
                         '</transition>')
        if self.gain_db:
            x.append(f'    <filter><property name="mlt_service">volume</property>'
                     f'<property name="level">{self.gain_db:.2f}</property></filter>')
        x += ['  </tractor>', '</mlt>']
        return "\n".join(x) + "\n"

    def save(self, path: str | Path) -> Path:
        path = Path(path)
        path.write_text(self.to_xml())
        return path

    def summary(self) -> str:
        return json.dumps({"frames": self.length(), "seconds": round(self.seconds(self.length()), 3),
                           "producers": len(self._producers),
                           "tracks": {t.name: len(t.entries) for t in self.tracks}})


def cp_db(k: int, n: int, fade_in: bool) -> float:
    """Volume (dB) at frame k of an n-frame constant-power fade; -60 dB stands for silence."""
    t = k / n
    g = math.sin(t * math.pi / 2) if fade_in else math.cos(t * math.pi / 2)
    return round(20 * math.log10(g), 2) if g > 1e-3 else -60.0
