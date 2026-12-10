#!/usr/bin/env python3
"""A talking-head edit in HLG 4K60: jump cuts of one camera file with crossfaded, denoised voice, a title that fades in
and out, and an optional picture-in-picture clip with rounded corners and a shadow.

    python examples/talking_head.py --camera cam.mov --cut 3.0:8.5 --cut 12.0:20.0 \
        [--pip screen.mp4] [--title "Hello HDR"] --out demo.mlt
    shotcut-hdr render demo.mlt demo.mp4

The camera must be HLG BT.2020 (10-bit) at the project frame rate. Each cut needs 2 frames of source on both sides
(crossfade handles).
"""
import argparse
import subprocess
import tempfile
from pathlib import Path

from shotcut_hdr import Project, VoiceCut, filters as F

ap = argparse.ArgumentParser()
ap.add_argument("--camera", required=True, type=Path)
ap.add_argument("--cut", action="append", required=True, help="SRC_IN:SRC_OUT seconds of the camera file")
ap.add_argument("--pip", type=Path, help="a clip shown in a rounded frame at the top right for the second half")
ap.add_argument("--title", default="Hello HDR")
ap.add_argument("--out", type=Path, default=Path("demo.mlt"))
a = ap.parse_args()

p = Project()                                  # 3840x2160, 60000/1001, BT.2020 HLG, Linear 10-bit GPU/CPU
cam = p.video_track("camera")                  # bottom layer
pip = p.video_track("pip")
titles = p.video_track("titles")

t, cuts = 0.0, []
for c in a.cut:
    s, e = (float(v) for v in c.split(":"))
    cam.add(a.camera, start=t, duration=e - s, src_in=s, filters=[F.rect(0, 0, 3840, 2160)])
    cuts.append(VoiceCut(a.camera, start=t, end=t + e - s, src_in=s))
    t += e - s
total = t

if a.pip:
    x, y, w, h = 2240, 160, 1440, 810
    pip.add(a.pip, start=total / 2, duration=total / 2, filters=[
        F.rect(x, y, w, h), F.rounded_corners(x, y, w, h, 36), F.drop_shadow()], audio=False)

# title: an sRGB PNG with alpha (made with ffmpeg here), brought down to HLG reference white
png = Path(tempfile.gettempdir()) / "shotcut-hdr-title.png"
subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=black@0.0:s=3840x2160,format=rgba",
                "-frames:v", "1", "-vf", f"drawtext=text='{a.title}':fontcolor=white:fontsize=150:x=200:y=1800:"
                "borderw=6:bordercolor=black@0.6", str(png)], check=True)
n = p.frames(min(4.0, total - 0.5))
titles.add(png, start=0.5, duration=p.seconds(n), image=True,
           filters=[F.graphics_white(), F.opacity_fade(n, p.frames(0.3))])

p.voice_track("voice", cuts, denoise=0.3)      # rnnoise latency compensated, constant-power crossfades
p.save(a.out)
print(a.out, p.summary())
