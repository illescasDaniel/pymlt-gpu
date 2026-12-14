# Changelog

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
