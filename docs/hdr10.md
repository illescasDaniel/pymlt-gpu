# HDR10 (PQ) and the SDR LUT for YouTube

`render` writes HLG by default. HLG needs no metadata and looks right on HDR screens, but YouTube makes its non-HDR
version by nearly copying the HLG signal, so graphics white comes out grey (186 of 255; the target was 237). An HDR10
file with metadata and an attached HDR-to-SDR LUT fixes that: YouTube makes the non-HDR version with your LUT.

```bash
pymlt-gpu render edit.mlt video.mkv --youtube                     # the tested combination: PQ + metadata + default LUT, AV1
pymlt-gpu render edit.mlt video.mkv --youtube --vcodec hevc_nvenc # the same with HEVC (also tested)
pymlt-gpu render edit.mlt video.mkv --youtube --sdr-lut my.cube   # your own LUT
pymlt-gpu render edit.mlt video.mp4 --transfer pq                 # plain HDR10, no LUT, .mp4 or .mkv
pymlt-gpu verify video.mkv --transfer pq --sdr-lut --project edit.mlt
```

```python
from pathlib import Path
from pymlt_gpu.render import Encode, render
render(Path("edit.mlt"), Path("video.mkv"), enc=Encode.youtube())
render(Path("edit.mlt"), Path("video.mp4"), enc=Encode(transfer="pq", hdr_metadata="1000,600,120"))
```

## Options

| Option | `Encode` field | Values |
|---|---|---|
| `--transfer` | `transfer` | `hlg` (default) or `pq`. PQ needs an HLG project; an SDR one is refused |
| `--youtube` | `Encode.youtube(...)` | `--transfer pq --sdr-lut default` with the PQ defaults below. Other options still apply; the output must be `.mkv` |
| `--sdr-lut` | `sdr_lut` | `none` (default), `default` or a 3D `.cube` file (PQ BT.2020 in, BT.709 out). `.mkv` only |
| `--hdr-metadata` | `hdr_metadata` | `auto` (default, measured), `PEAK,MAXCLL,MAXFALL` in nits, or `none` |
| `--vcodec` | `vcodec` | PQ: `libsvtav1` (default, preset 8, on the CPU) or `hevc_nvenc`. `av1_nvenc` is refused: it leaves the metadata out of the video stream |
| `--cq` | `cq` | PQ default 18 (CRF) for `libsvtav1`, 16 for `hevc_nvenc` |
| `--hlg-vcodec`, `--hlg-cq` | `hlg_vcodec`, `hlg_cq` | the HLG intermediate: `av1_nvenc` (`hevc_nvenc` with `--vcodec hevc_nvenc`), 14. On a GPU without AV1 encoding use `--hlg-vcodec hevc_nvenc` |

**No LUT in `.mp4`.** The LUT travels as a file attachment (`application/x-cube`), a Matroska feature; MP4 has no standard
one, and nobody has tested a LUT in MP4 on YouTube. `render` stops before rendering and says so.

## How it works

1. The GPU renders the project in HLG as always (the intermediate stays in the work folder).
2. MaxCLL and MaxFALL are measured on its key frames (one every 120 frames), for a 1000-nit display. MaxCLL is the 99.99th
   percentile of the brightest frame, so single noisy pixels don't set it; a short flash between key frames can be missed.
   The mastering display is P3-D65 with 0.005 nit black and a peak of 400 nits if MaxCLL is up to 400, else 1000.
3. `mdcv` and `clli` boxes are written into the intermediate; the decoder passes them on, and they end up in the output's
   container (MP4 boxes or MKV elements) and video stream (AV1 metadata OBUs or HEVC SEI).
4. zscale converts HLG to PQ (`npl=1000`) with dithering, the encoder runs, and the LUT is attached. SVT-AV1 at 4K ran at
   about 35 fps on a laptop CPU, after the GPU pass.

**The ffmpeg.** Step 4 needs the encoder, `zscale` and `libopus`. pymlt-gpu tries the runtime's ffmpeg and then the one on
`PATH`, with a real test encode that looks for the metadata, and explains what each lacks if neither works. melty's
own can do both encoders since v0.2.0. Up to v0.1.3 it has no `libsvtav1`, and its `hevc_nvenc` silently writes no metadata,
so there both come from `PATH` (tested: FFmpeg 9.1, SVT-AV1 4.3).

**The default LUT** has 33 points and is made for BT.709 gamma 2.4: graphics white (203 nits) lands on 239 of 255 and
highlights roll off smoothly to 255 at 1000 nits.

## Tested on YouTube, and not

2026-12-22, SDR version of a white card, target 237 of 255:

| Upload | White |
|---|---|
| HLG | 186 |
| HLG + LUT | 185 (LUT ignored) |
| PQ + 65-point LUT, no metadata, AV1, MKV | 193 |
| **PQ + metadata + 33-point LUT, HEVC, MKV** | **236** |
| **PQ + metadata + 33-point LUT, AV1 (SVT-AV1), MKV** | **235** |

Those files came from the scripts this feature was ported from. pymlt-gpu's own output has the same LUT values, metadata
boxes and conversion as theirs, but has not been uploaded itself.

Not known or not tested on YouTube:

- whether the missing metadata or the 65-point LUT caused the 193. Keep both the metadata and 33 points; `render` warns
  about anything else;
- a PQ `.mp4`, PQ without a LUT, and a LUT in MP4;
- metadata only in the container (what `av1_nvenc` gives);
- LUTs other than the default one.
