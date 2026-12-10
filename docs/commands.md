# Commands

| Command | What it does |
|---|---|
| `shotcut-hdr setup --appimage X.AppImage` | extracts the AppImage (its melt has a working GPU path) |
| `shotcut-hdr versions` | the Shotcut/MLT/movit versions found vs the tested ones |
| `shotcut-hdr validate edit.mlt` | DTD (xmllint) + every property of every filter/transition/producer against MLT's own service metadata: unknown names, types, ranges |
| `shotcut-hdr render edit.mlt out.mp4` | validate, audio pass + loudness (`--lufs`), GPU video (`--vcodec av1_nvenc` or `hevc_nvenc`, `--cq`), mux, verify |
| `shotcut-hdr verify out.mp4 --project edit.mlt` | 10-bit, BT.2020/HLG tags, the `colr` box, frame count, loudness |
| `shotcut-hdr sync source.mov out.mp4 T --expect S` | where the output's audio at T comes from in the source (OK within 5 ms; compute S from frame-rounded times) |
| `shotcut-hdr compare T sheet.png a.mp4 b.mp4` | tone-mapped side-by-side frames |
| `shotcut-hdr to709 in-hlg.mov out-709.mov` | the 709-primaries variant of an alpha HLG asset |

Validation catches typos and bad values, not semantic mistakes: a render without `yuv420p10` or a double in-point is
valid MLT. That is what `verify`, `sync` and `compare` are for; check a frame of every new kind of layer against its
source or a reference before trusting a long render.
