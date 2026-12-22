# Changelog

## [Unreleased]

## [0.8.0] - 2026-12-22

### Added
- Rounded corners and shadows on the GPU: with a melty that has `movit.rounded_shadow` (v0.2.0), `render` replaces each
  `qtcrop` + `dropshadow` pair in its own copy of the project, so existing projects get it unchanged. A 54 s 4K60 window
  with two such layers: 120 -> 80 s. The picture is not bit-identical: about 60 dB PSNR (luma) before the encoder, because
  the layer no longer passes through 8 bits. Only opaque sources that fill their rectangle are replaced; the log says how
  many were and why others weren't. `--cpu-shadows` / `Encode(gpu_shadows=False)` keeps the old path. `pymlt_gpu.shadows`.
- HDR10 output: `render --transfer pq` converts the HLG render to PQ and writes ST 2086 mastering metadata plus MaxCLL/MaxFALL,
  measured on the key frames, into the video stream and the container (`--hdr-metadata auto|none|PEAK,MAXCLL,MAXFALL`), in
  `.mkv` or `.mp4`. Encoded by SVT-AV1 (preset 8, CRF 18) or `hevc_nvenc`; `av1_nvenc` is refused, it leaves the metadata
  out of the stream. `--hlg-vcodec` and `--hlg-cq` set the HLG intermediate. HLG stays the default.
- `--sdr-lut default|FILE.cube|none` attaches an HDR-to-SDR LUT (`application/x-cube`), `.mkv` only.
- `--youtube` / `Encode.youtube()`: PQ + metadata + the default LUT + AV1. On YouTube (2026-12-22) this combination gave white
  235 of 255 in the non-HDR version (HEVC 236) against 186 for HLG; it was tested with files from the scripts this was ported
  from. A LUT in MP4, PQ in MP4 and other LUT sizes were not tested there. `docs/hdr10.md`.
- `verify --transfer pq [--sdr-lut] [--no-hdr-metadata]`: PQ tags, the metadata in the container and in the stream, the LUT.
  `verify.check_hdr10()`, `verify.check_audio()`, `pymlt_gpu.hdr10`.
- The PQ pass takes the runtime's ffmpeg or PATH's, whichever passes a test encode (melty's does since v0.2.0).

### Changed
- `setup` installs melty v0.2.0: the GPU shadow filter, SVT-AV1, and HDR10 metadata from `hevc_nvenc`. **It needs NVIDIA
  driver 570 or newer** (520 before), for every render. With an older driver keep melty v0.1.3
  (`pymlt-gpu setup --melty-version v0.1.3`).
- `verify` (and the check after `render`) also reports a missing audio stream or one whose length differs from the video by
  more than 0.25 s, and no longer asks an MKV for the MP4 `colr` box.
- `Encode.vcodec` and `Encode.cq` default to `"auto"` and `None`, which resolve to `av1_nvenc` and 18 as before for HLG and SDR.
- `compare` tone-maps PQ files too.

## [0.7.0] - 2026-12-21

### Changed
- The video pass never waits forever on a melt. Every melt (each parallel piece, and the single melt of `--jobs 1`)
  is watched: one whose log reports an NVENC error (`EncodePicture failed`, `error with video encode`,
  `OpenEncodeSessionEx failed`, `Failed locking bitstream buffer`), one whose frame counter and output file have not
  grown for `--stall-seconds` (default 180; 0 = no limit), and one that exits with an error or the wrong number of
  frames is stopped (SIGTERM, SIGKILL 10 s later) and rerun up to `--retries` times (default 2), 10 s x k after the
  k-th failure, while the other workers go on. The log of each failed attempt is kept (`0002.attempt1.log`); after
  the last retry the render fails with the piece's log path. On 2026-12-21 a piece hit `EncodePicture failed!:
  unsupported device (2)` while other GPU jobs held the encoder; melt went on printing frames, then hung, and the
  render waited on it for 50 minutes. `Encode.stall_seconds`, `Encode.retries`, `render.run_pieces()`,
  `render.LogWatch`, `render.stop_melt()`.
- The single-melt video pass (`--jobs 1`) now also checks the frame count of its output.

## [0.6.0] - 2026-12-21

### Changed
- `setup` installs melty v0.1.3, whose MLT renders faster with the same output: movit uploads the frame's own image
  instead of a copy, the final 4:4:4 -> 4:2:0 conversion runs on the encoder thread instead of the render thread, and
  the qt `dropshadow` filter replays the unchanged parts of a static layer's shadow. A 54 s 4K60 window of a real
  edit renders in ~133 s instead of 162 s (-18 %), every frame bit-identical.

## [0.5.1] - 2026-12-20

### Changed
- `setup` installs melty v0.1.2: the qt `dropshadow` filter reuses its shadow while the layer's shape stays the same
  (a 100 s 4K60 window 396 -> 348 s, output bit-identical), and FFmpeg keeps its symbols for profiling.

## [0.5.0] - 2026-12-20

### Changed
- `--memory-max` (and `Encode.memory_max`) defaults to `auto`: 20G as before, or 70 % of the RAM on machines where
  that is less (a 16 GB machine gets 11G, so 1 worker instead of 3 that would be OOM-killed). This 32 GB laptop keeps
  20G and 3 workers. `render.default_memory_max()`.
- `setup` installs melty v0.1.1 (rnnoise and movit at -O2: the audio pass is 2.3x faster, output bit-identical).

## [0.4.0] - 2026-12-20

### Added
- `pymlt-gpu setup` with no options downloads melty (`runtime.MELTY_TESTED`, v0.1.0; `--melty-version latest` or a
  tag for another) from https://github.com/illescasDaniel/melty, checks it against the release's SHA256SUMS, unpacks
  it into `~/.local/share/pymlt-gpu` and points the `melty` link there (atomically). With nothing set, every command
  then uses that prefix and its ffmpeg/ffprobe: no `PYMLT_GPU_PREFIX` needed. Runtime order: `--mlt-prefix`,
  `--mlt-dir`, `PYMLT_GPU_PREFIX`, `PYMLT_GPU_DIR`, the `melty` link, the AppImage's default folder.
  `setup --prefix-tarball` sets the link too. `runtime.setup_melty()`, `runtime.melty_latest()`.

### Changed
- `setup --appimage` is now the opt-in path; `versions` shows the tested melty release.

## [0.3.0] - 2026-12-20

### Changed
- `render` keeps the GPU busy: the video pass runs `--jobs` melts at once (default 0 = auto: as many as fit in the
  free GPU memory at ~2 GB each and in `--memory-max` at ~6.5 GB each, at most 3; 4 were slower than 3 on an 8 GB
  card with the 20G cap, most likely from memory reclaim), each on pieces of the timeline
  (`--chunk-seconds`, default 30, GOP-aligned, smaller pieces at the end), joined with ffmpeg's concat demuxer
  (stream copy). In GPU mode MLT renders every frame on one thread (decode hand-off, CPU filters such as qtcrop and
  dropshadow, GPU<->CPU copies, the movit chain, the 10-bit read-back), so one melt left the GPU 20-30 % busy; MLT's
  own parallel mode (`real_time=-2`) breaks movit. Each worker has its own GL context, decoders and NVENC session;
  all of them share one memory cap (a systemd slice, `--memory-max`). `--jobs 1` is the single-melt render of 0.2.0.
  On an 11 min 4K60 HLG edit (RTX 4070 laptop): 2 h 02 min -> 48 min together with a patched MLT Qt module
  (2.5x; GPU SM 23 % -> 45 %); 2.2x from pymlt-gpu alone on a 100 s test window. Audio bit-identical; video
  bit-identical inside the first piece, the rest differs only by NVENC restarts at piece starts (PSNR >= 53.8 dB).
- The video pass renders a copy of the project without the audio tracks (audio-only tracks become one blank of the
  same length, `audio_index=-1` on every avformat producer): the `multi` consumer behind `qglsl` pulled and processed
  every frame's audio (decode, mix, rnnoise) on the render thread although it was thrown away. Bit-identical video.
  `--with-audio-in-video-pass` for the old behaviour.
- The audio pass runs on the CPU while the GPU renders the video, instead of before it.
- Render log lines are flushed as they happen (a redirected log showed nothing until the end).

### Added
- A [melty](https://github.com/illescasDaniel/melty) prefix (v0.1.0) as the runtime, instead of the Shotcut AppImage: melt, MLT, movit, Qt and FFmpeg (NVENC, libopus)
  built from pinned sources into one relocatable folder (layout `bin/melt`, `lib/mlt-7`, `share/mlt-7`).
  `PYMLT_GPU_PREFIX=<prefix>` or `--mlt-prefix <prefix>`; `--mlt-dir`/`PYMLT_GPU_DIR` accept either layout too.
  With a prefix, its `bin/ffmpeg` and `bin/ffprobe` run the join, the Opus mux, the loudness measurement and
  `verify` (`runtime.tool()`), so the whole render runs on one pinned stack; with the AppImage they still come from
  `PATH`. `setup --prefix-tarball melty-<version>-linux-x86_64.tar.zst` unpacks a release (`runtime.setup_prefix()`).
  `runtime.is_prefix()`.
- `render --frames FIRST:LAST` renders only that window of the timeline (quick checks of a row).
- `PYMLT_GPU_MLT_MODULES`: a folder of MLT modules to use instead of the AppImage's, e.g. a libmltqt6.so built from
  the patched MLT at https://github.com/illescasDaniel/mlt (branch `perf/qt-bbox`: qtcrop and dropshadow work on the
  layer's area instead of the whole frame; bit-exact, about 1.25x per melt on presenter rows) until MLT/Shotcut ship it.
- `render.plan_chunks()`, `render.video_pass()`, `render.render_copy(video_only=..., autoclose=...)`,
  `runtime.popen_melt()`, `runtime.memory_slice()`.


## [0.2.0] - 2026-12-14

### Fixed
- Long renders run at bounded memory. melt kept every clip's decoder open until it exited, so memory grew with
  every clip reached (an 11-min 4K edit with 188 producers was OOM-killed at frame 7607 of 41186 under the 20 GB
  cap). `render` now renders a copy of the project with `autoclose=1` on every playlist, so MLT closes the clips behind
  the play head. The output is bit-identical; the project file itself is not changed (Shotcut needs it without
  autoclose to scrub back).

### Added
- `render --decoder-threads N` (`Encode.decoder_threads`, default 2): threads per source decoder
  (`MLT_AVFORMAT_THREADS`). 2 instead of FFmpeg's one per core cuts memory by about 40 % (6.7 vs 10.9 GB on 4K screen
  rows) for about 10 % less speed there; `--decoder-threads 0` restores FFmpeg's default.
- `render --no-autoclose` (`Encode.autoclose=False`) for the old behaviour.
- `render` logs the video pass's peak RSS; `runtime.run_melt(env_extra=...)`; `render.render_copy()`.

## [0.1.0] - 2026-12-10

First release: `Project` builder for MLT projects (HLG 4K60 by default, SDR too) with the known fixes built in, the
`pymlt-gpu` CLI (setup, versions, validate, render, verify, sync, compare, to709), and docs for every HDR gotcha.
