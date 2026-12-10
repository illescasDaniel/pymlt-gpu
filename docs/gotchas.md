# HDR gotchas

Found on Shotcut 26.11.15, MLT 7.43.0, movit 8.0.3 (NVIDIA, Linux). Each fix is built into shotcut-hdr.

| Symptom | Cause | Fix (built in) |
|---|---|---|
| Reds look pink and over-saturated; skin and oranges shift hue (about -7 to -9 deg) | Without `mlt_image_format=yuv420p10` on the consumer, movit's RGBA output branch converts BT.2020 to Rec.709 primaries, and the file is still tagged BT.2020 | `render` always passes `0.mlt_image_format=yuv420p10` |
| Alpha graphics (ProRes 4444 overlays) look washed out once the above is fixed | MLT hands RGBA sources to movit as Rec.709 primaries | `shotcut-hdr to709` makes a 709-primaries variant of each alpha HLG asset (exact inverse of movit's curve) |
| White sRGB titles glare at HLG peak | movit maps sRGB white near 10-bit code 919, not BT.2408 reference white (about 718) | `filters.graphics_white()` (gain 0.587) on PNG titles |
| GPU render aborts: "GLSL ES doesn't allow use of reserved word sample" | Under Wayland, Qt gives movit a GLSL ES context; its resample shader doesn't compile on NVIDIA | melt runs with `QT_QPA_PLATFORM=xcb` (XWayland, desktop GL) |
| Every clip starts late by its in-point | A producer with `in=<cut>` plus an entry with the same `in` applies the in-point twice | producers are written with `in="0"`; the cut lives on the playlist entry |
| GPU composite renders black | avformat producers without Shotcut's properties, or a different track layout | `length`, `eof=pause`, `seekable=1`, `shotcut:skipConvert=1`; bottom track's `movit.overlay` disabled, higher tracks composite onto track 1, one `mix` per track |
| Voice 33 ms late after denoising | MLT's `rnnoise` filter delays its output by 2 frames | `Project.voice_track` starts each voice clip 2 frames earlier (same source in-point) |
| ffmpeg denoisers do nothing / spam "Unexpected return format" | `avfilter.afftdn`, `anlmdn` return a sample format MLT doesn't accept | use `filters.rnnoise()` (Shotcut's "Reduce Noise: Audio") |
| Hard audio cuts | - | `voice_track` alternates two tracks with constant-power crossfades (4 frames per cut, fade-in/out at the ends) |
| Output is 720x576 25 fps / RAM grows ~45 MB per frame | `colorspace=2020` on the consumer resets the profile to PAL and leaks with audio | never set it on the consumer; the profile carries `colorspace="2020"` |
| OOM kill around 75 % of a 4K render | a 4K GPU render grows past 12 GB | `render` runs melt in a `systemd-run --scope -p MemoryMax=20G` |
| Last frame missing | muxing with `-shortest` when the WAV is a fraction of a frame shorter | mux with `-frames:v <project length>` |
| Black output with `rgba64` | `0.mlt_image_format=rgba64` | use `yuv420p10` |
| Distro build crashes in GPU mode (SIGABRT in `GlslManager::render_frame_rgba64`) | Arch's Shotcut 26.11.15 + MLT 7.42 | use the melt bundled in the official AppImage (`shotcut-hdr setup`) |
| Grade values from another editor look wrong | movit has no HLG curve: its "linear" is the Rec.709 curve | fit the grade to a reference instead ([docs/matching-a-look.md](matching-a-look.md)) |
| MLT's DTD won't load in xmllint | `mlt-xml.dtd` line 34 is malformed in 7.43 | a fixed copy ships in `shotcut_hdr/data/` |

These were found on the versions above. Run `shotcut-hdr versions` to compare yours; other releases may behave
differently.
