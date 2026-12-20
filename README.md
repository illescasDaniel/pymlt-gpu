<p align="center"><img src="assets/icon.svg" width="112" alt="pymlt-gpu icon: a film frame with a bright HDR gradient"></p>

<h1 align="center">pymlt-gpu</h1>

<p align="center">
  <a href="https://pypi.org/project/pymlt-gpu/"><img src="https://img.shields.io/pypi/v/pymlt-gpu" alt="PyPI version"></a>
  <a href="https://pypi.org/project/pymlt-gpu/"><img src="https://img.shields.io/pypi/pyversions/pymlt-gpu" alt="Python versions"></a>
  <a href="https://github.com/illescasDaniel/pymlt-gpu/actions/workflows/ci.yml"><img src="https://github.com/illescasDaniel/pymlt-gpu/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue" alt="MIT license"></a>
</p>

Build [MLT](https://www.mltframework.org) video projects in Python and render them **on the GPU** (movit + NVENC),
with **HDR (HLG) 4K** AV1 + Opus done right: the colour, sync and memory problems are already solved. SDR works too.
Made for scripted edits, including ones an AI coding agent writes: every render is validated before it starts and
verified after it ends. MLT is the engine behind Shotcut, so the projects also open in the Shotcut GUI, and the
renderer comes from the official Shotcut AppImage (its MLT build has a working GPU path).

<p align="center"><img src="assets/pipeline.svg" alt="Pipeline: Python script, validate, audio pass with loudness and GPU video render in parallel, mux, verify"></p>

Text version: a Python script writes the MLT project → `validate` (DTD + MLT metadata) → audio pass (gain to -14 LUFS)
and GPU video pass (movit + NVENC AV1 10-bit) → mux with an exact frame count + Opus → `verify` (HLG tags, `colr`
box, frames, loudness).

## Quick start

```bash
pip install "pymlt-gpu[verify]"
pymlt-gpu setup --appimage ~/Downloads/shotcut-linux-x86_64-26.11.15.AppImage
export PYMLT_GPU_DIR=~/.local/share/pymlt-gpu/mlt/squashfs-root
python examples/talking_head.py --camera cam.mov --cut 2:9 --cut 15:24 --out demo.mlt
pymlt-gpu render demo.mlt demo.mp4
```

Or run on a [melty](https://github.com/illescasDaniel/melty) prefix (the same stack built from pinned sources, FFmpeg CLI
included; download `melty-<version>-linux-x86_64.tar.zst` from its [releases](https://github.com/illescasDaniel/melty/releases)):
`pymlt-gpu setup --prefix-tarball melty-<version>-linux-x86_64.tar.zst`, then `export PYMLT_GPU_PREFIX=<printed path>`
(or `--mlt-prefix <path>`).

```python
from pymlt_gpu import Project, VoiceCut, filters as F

p = Project()                                   # 3840x2160, 59.94 fps, BT.2020 HLG, Linear 10-bit GPU/CPU
p.video_track("camera").add("cam.mov", start=0, duration=7, src_in=2, filters=[F.rect(0, 0, 3840, 2160)])
p.voice_track("voice", [VoiceCut("cam.mov", start=0, end=7, src_in=2)], denoise=0.3)
p.save("edit.mlt")
```

The output is AV1 10-bit, 3840x2160 at 59.94 fps, BT.2020 HLG (with the MP4 `colr` box players need), Opus 320k,
-14 LUFS, with no intermediate master file.

## Why

MLT's GPU mode (Shotcut's "Linear 10-bit GPU/CPU") can composite and grade HLG on the GPU, and NVENC can encode it in the same
pass, but a correct headless render needs about fifteen non-obvious fixes. The worst one: without
`mlt_image_format=yuv420p10` movit outputs Rec.709 primaries in a file tagged BT.2020, so reds turn pink. All of them
are built in and listed in [docs/gotchas.md](docs/gotchas.md).

On a real 2:48 edit (10063 frames, 4K60, camera, animated panels, titles, music) it rendered the final AV1 in
**14 min**, against **31 min** for the previous route (a CPU-bound ProRes master plus an ffmpeg encode), on an RTX
laptop GPU.

## Requirements and limits

- Linux with an NVIDIA GPU and NVENC (AV1 needs RTX 40-series or newer; else `--vcodec hevc_nvenc`). Only NVIDIA on
  Linux has been tested.
- The official Shotcut AppImage (tested 26.11.15: MLT 7.43.0, movit 8.0.3; `pymlt-gpu versions` compares yours),
  `ffmpeg`/`ffprobe` with `zscale` and `libopus`, `xmllint`, optionally `systemd-run` for the memory cap.
- Python 3.11+; `numpy` for `sync` and `compare` (the `verify` extra).
- HLG BT.2020 sources at the project frame rate. SDR: `Project(hlg=False)`.

## Tests

```bash
uv run pytest                                   # offline: XML structure, crossfades, DTD, value checks
PYMLT_GPU_DIR=... uv run pytest               # also checks properties against the real MLT metadata
```

End to end (2026-12-10, 0.1.0, Shotcut 26.11.15, RTX laptop GPU): `examples/talking_head.py` on a 16 s HLG camera clip
with a picture-in-picture and a title rendered in 90 s; `verify` OK (10-bit, HLG tags, `colr` box, 959 frames),
-14.0 LUFS, colour within 0.5 of 1023 code values of the source, audio and picture in sync.

## Docs

- [Library](docs/library.md): tracks, filters, voice with denoise and crossfades
- [Commands](docs/commands.md): setup, validate, render, verify, sync, compare, to709
- [HDR gotchas](docs/gotchas.md): every problem found and its fix
- [Matching a look](docs/matching-a-look.md): fitting a movit grade to a reference

## License

MIT. Shotcut and MLT are separate projects (GPL/LGPL); this library writes their XML and runs their binaries.
