# HDR gotchas

Found on Shotcut 26.11.15, MLT 7.43.0, movit 8.0.3 (NVIDIA, Linux). Each fix is built into pymlt-gpu.

| Symptom | Cause | Fix (built in) |
|---|---|---|
| Reds look pink and over-saturated; skin and oranges shift hue (about -7 to -9 deg) | Without `mlt_image_format=yuv420p10` on the consumer, movit's RGBA output branch converts BT.2020 to Rec.709 primaries, and the file is still tagged BT.2020 | `render` always passes `0.mlt_image_format=yuv420p10` |
| Alpha graphics (ProRes 4444 overlays) look washed out once the above is fixed | MLT hands RGBA sources to movit as Rec.709 primaries | `pymlt-gpu to709` makes a 709-primaries variant of each alpha HLG asset (exact inverse of movit's curve) |
| White sRGB titles glare at HLG peak | movit maps sRGB white near 10-bit code 919, not BT.2408 reference white (about 718) | `filters.graphics_white()` (gain 0.587) on PNG titles |
| GPU render aborts: "GLSL ES doesn't allow use of reserved word sample" | Under Wayland, Qt gives movit a GLSL ES context; its resample shader doesn't compile on NVIDIA | melt runs with `QT_QPA_PLATFORM=xcb` (XWayland, desktop GL) |
| Every clip starts late by its in-point | A producer with `in=<cut>` plus an entry with the same `in` applies the in-point twice | producers are written with `in="0"`; the cut lives on the playlist entry |
| GPU composite renders black | avformat producers without Shotcut's properties, or a different track layout | `length`, `eof=pause`, `seekable=1`, `shotcut:skipConvert=1`; bottom track's `movit.overlay` disabled, higher tracks composite onto track 1, one `mix` per track |
| Voice 33 ms late after denoising | MLT's `rnnoise` filter delays its output by 2 frames | `Project.voice_track` starts each voice clip 2 frames earlier (same source in-point) |
| ffmpeg denoisers do nothing / spam "Unexpected return format" | `avfilter.afftdn`, `anlmdn` return a sample format MLT doesn't accept | use `filters.rnnoise()` (Shotcut's "Reduce Noise: Audio") |
| Hard audio cuts | - | `voice_track` alternates two tracks with constant-power crossfades (4 frames per cut, fade-in/out at the ends) |
| Output is 720x576 25 fps / RAM grows ~45 MB per frame | `colorspace=2020` on the consumer resets the profile to PAL and leaks with audio | never set it on the consumer; the profile carries `colorspace="2020"` |
| Memory grows with every clip and a long 4K edit is OOM-killed (an 11-min edit hit 20 GB at frame 7607) | melt never closes a clip's decoder: each clip the play head reaches keeps its FFmpeg decoder (one thread per core plus frame buffers, 0.5-1 GB at 4K) until melt exits; `MLT_AVFORMAT_PRODUCER_CACHE` doesn't help | `render` renders a copy of the project with `autoclose=1` on every playlist (MLT closes the clips behind the play head; bit-identical output), under a `systemd-run --scope -p MemoryMax=20G` cap. source decoders use 2 threads (`--decoder-threads`, default 2; 0 = one per core: ~10 % faster on 4K screen clips, ~60 % more memory) |
| Last frame missing | muxing with `-shortest` when the WAV is a fraction of a frame shorter | mux with `-frames:v <project length>` |
| Black output with `rgba64` | `0.mlt_image_format=rgba64` | use `yuv420p10` |
| Distro build crashes in GPU mode (SIGABRT in `GlslManager::render_frame_rgba64`) | Arch's Shotcut 26.11.15 + MLT 7.42 | use the melt bundled in the official AppImage (`pymlt-gpu setup`) |
| GPU render runs at 20-30 % GPU use (4K60 edit: ~7 fps) | in GPU mode MLT renders each frame on one thread: decode hand-off, CPU filters (qtcrop, dropshadow on a 4K frame), GPU<->CPU copies, movit, the 10-bit read-back, and even the audio (the `multi` consumer behind `qglsl` pulls every frame's audio although `an=1`); MLT's parallel mode (`real_time=-2` or lower) breaks movit ("no conversion from rgba to glsl") | `render` runs `--jobs` melts (default: as many as fit in free GPU memory, at most 3) on GOP-aligned pieces of the timeline, joined with the concat demuxer (stream copy), from a copy without the audio tracks; the audio pass runs alongside. Each worker needs ~2 GB of VRAM and ~6.5 GB of RAM under the shared `--memory-max`; 4 workers (8 GB card, 20G cap) were slower than 3, most likely from memory reclaim, so `--jobs` above auto is rarely worth it |
| A render hangs for ever with no progress | NVENC fails when other GPU jobs hold it (`EncodePicture failed!: unsupported device (2)` in the piece's log); melt goes on printing frames, then hangs without exiting | every video melt is watched: an encoder error in its log or `--stall-seconds` (default 180) without progress stops it, and it is rerun up to `--retries` times (default 2) before the render fails with the log path. Better: keep other GPU encodes off while rendering |
| White is grey in YouTube's non-HDR version | YouTube nearly copies the HLG signal into it, where white sits at 75 % | `render --youtube`: HDR10 with metadata and an attached SDR LUT ([hdr10.md](hdr10.md)) |
| HDR10 file without metadata in the video stream | `av1_nvenc` writes no metadata OBUs; `hevc_nvenc` in an FFmpeg like melty v0.1.3's writes no SEI, without a warning | PQ refuses `av1_nvenc`, and a test encode picks an ffmpeg that writes it; `verify --transfer pq` reads the stream itself |
| Grade values from another editor look wrong | movit has no HLG curve: its "linear" is the Rec.709 curve | fit the grade to a reference instead ([docs/matching-a-look.md](matching-a-look.md)) |
| MLT's DTD won't load in xmllint | `mlt-xml.dtd` line 34 is malformed in 7.43 | a fixed copy ships in `pymlt_gpu/data/` |

These were found on the versions above. Run `pymlt-gpu versions` to compare yours; other releases may behave
differently.
