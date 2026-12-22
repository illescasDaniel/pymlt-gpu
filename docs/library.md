# Library

```python
from pymlt_gpu import Project, VoiceCut, filters as F

p = Project()                                   # 3840x2160, 60000/1001, BT.2020 HLG, Linear 10-bit GPU/CPU
cam = p.video_track("camera")                   # tracks composite in creation order, bottom first
cam.add("cam.mov", start=0, duration=7, src_in=2, filters=[F.rect(0, 0, 3840, 2160)])
slide = p.video_track("panel")
slide.add("panel-709.mov", start=1, duration=6, filters=[
    F.rect_keys([(0, (3840, 0, 1520, 2160)), (36, (2320, 0, 1520, 2160))])])   # slide in over 0.6 s
p.video_track("titles").add("title.png", start=1.5, duration=4, image=True,
                            filters=[F.graphics_white(), F.opacity_fade(p.frames(4), p.frames(0.3))])
p.voice_track("voice", [VoiceCut("cam.mov", start=0, end=7, src_in=2)], denoise=0.3)
p.save("edit.mlt")
```

Render from Python with `pymlt_gpu.render.render(project, out, enc=Encode(...))`; `Encode.youtube()` or
`Encode(transfer="pq")` for HDR10 ([hdr10.md](hdr10.md)).

Times in seconds are rounded to whole frames. Filters (`pymlt_gpu.filters`): `rect`, `rect_keys` (GPU
position/size, keyframed), `opacity`, `opacity_fade`, `lift_gamma_gain`, `saturation`, `graphics_white`, `crop`,
`rounded_corners` and `drop_shadow` (CPU; one right after the other, they run on the GPU at render time, see
[gotchas](gotchas.md)), `volume` (keyframed dB), `rnnoise`. Any other MLT filter:
`Filter("service", {...})`; `validate` checks its properties.
