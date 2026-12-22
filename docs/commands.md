# Commands

| Command | What it does |
|---|---|
| `pymlt-gpu setup` | downloads the tested melty release from GitHub (`--melty-version latest` or a tag for another), checks it against the release's SHA256SUMS, unpacks it into `~/.local/share/pymlt-gpu` and points the `melty` link there, which makes it the default runtime; `--prefix-tarball X.tar.zst` for a tarball you have; `--into DIR` elsewhere (then set `PYMLT_GPU_PREFIX`) |
| `pymlt-gpu setup --appimage X.AppImage` | extracts the Shotcut AppImage instead (its melt has a working GPU path; set `PYMLT_GPU_DIR`) |
| `pymlt-gpu versions` | the melty/Shotcut, MLT and movit versions found vs the tested ones |
| `pymlt-gpu validate edit.mlt` | DTD (xmllint) + every property of every filter/transition/producer against MLT's own service metadata: unknown names, types, ranges |
| `pymlt-gpu render edit.mlt out.mp4` | validate, audio pass + loudness (`--lufs`, on the CPU while the video renders), GPU video (`--vcodec av1_nvenc` or `hevc_nvenc`, `--cq`; HLG, or HDR10 with `--transfer pq` / `--youtube`, see [hdr10.md](hdr10.md)) by `--jobs` parallel melts (default 0 = auto from free GPU memory, at most 3) on pieces of `--chunk-seconds` (default 30) joined losslessly, mux, verify; bounded memory on long edits (renders an `autoclose` copy, all workers under one `--memory-max` cap (default auto: 20G, or 70 % of the RAM on smaller machines); 2 threads per source decoder, `--decoder-threads 0` for one per core, `--no-autoclose` for the old behaviour); `--frames FIRST:LAST` renders only a window (quick checks); rounded corners + shadow run on the GPU where melty has the filter, `--cpu-shadows` keeps them on the CPU; `--jobs 1 --with-audio-in-video-pass` is the 0.2.0 video pass; every video melt is stopped and rerun (`--retries`, default 2) when its log shows an NVENC error or it makes no progress for `--stall-seconds` (default 180, 0 = no limit), the failed attempts' logs kept as `NNNN.attemptK.log` |
| `pymlt-gpu verify out.mp4 --project edit.mlt` | 10-bit, BT.2020/HLG tags, the `colr` box (MP4), frame count, audio present and as long as the video, loudness. `--transfer pq` for an HDR10 file: PQ tags, mastering metadata and MaxCLL/MaxFALL in the container and in the video stream (`--no-hdr-metadata` skips that), the attached LUT is complete (`--sdr-lut` fails without one) |
| `pymlt-gpu sync source.mov out.mp4 T --expect S` | where the output's audio at T comes from in the source (OK within 5 ms; compute S from frame-rounded times) |
| `pymlt-gpu compare T sheet.png a.mp4 b.mp4` | tone-mapped side-by-side frames (HLG and PQ files can be mixed) |
| `pymlt-gpu to709 in-hlg.mov out-709.mov` | the 709-primaries variant of an alpha HLG asset |

Validation catches typos and bad values, not semantic mistakes: a render without `yuv420p10` or a double in-point is
valid MLT. That is what `verify`, `sync` and `compare` are for; check a frame of every new kind of layer against its
source or a reference before trusting a long render.
