"""pymlt-gpu command line."""
from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

from . import runtime
from .render import Encode, loudness, project_frames, render
from .validate import validate
from . import verify


def to709(src: Path, dst: Path) -> None:
    """Alpha HLG asset (e.g. ProRes 4444 yuva444p12le, BT.2020) -> the 709-primaries variant the GPU path needs.
    MLT hands RGBA sources to movit as Rec.709 primaries, so a BT.2020 alpha clip would come out desaturated.
    tin=bt709 mirrors the curve movit uses, so the round trip is exact; alpha is kept."""
    vf = ("zscale=pin=bt2020:tin=bt709:min=bt2020nc:rin=tv:p=bt709:t=bt709:m=bt2020nc:r=tv,format=yuva444p12le,"
          "setparams=color_primaries=bt709:color_trc=arib-std-b67:colorspace=bt2020nc")
    subprocess.run([runtime.tool("ffmpeg"), "-v", "error", "-n", "-i", str(src), "-vf", vf, "-c:v", "prores_ks", "-profile:v", "4444",
                    "-pix_fmt", "yuva444p12le", "-color_primaries", "bt709", "-color_trc", "arib-std-b67",
                    "-colorspace", "bt2020nc", "-an", str(dst)], check=True)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="pymlt-gpu", description=__doc__)
    ap.add_argument("--mlt-dir", help="extracted Shotcut AppImage (squashfs-root) or melty prefix; default "
                    "$PYMLT_GPU_PREFIX, then $PYMLT_GPU_DIR, then the melty that `setup` installed")
    ap.add_argument("--mlt-prefix", help="melty prefix (bin/melt; its ffmpeg/ffprobe are used too); overrides --mlt-dir")
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("setup", help="download melty (the default runtime), or unpack a melty tarball, or extract "
                       "the Shotcut AppImage")
    g = s.add_mutually_exclusive_group()
    g.add_argument("--melty-version", default=runtime.MELTY_TESTED,
                   help=f"melty release to download: a tag or 'latest' (default {runtime.MELTY_TESTED}, the tested one)")
    g.add_argument("--prefix-tarball", type=Path, help="a melty-<version>-linux-x86_64.tar.zst you already have")
    g.add_argument("--appimage", type=Path, help="the Shotcut AppImage, instead of melty")
    s.add_argument("--into", type=Path, help="default ~/.local/share/pymlt-gpu (melty) or "
                   "~/.local/share/pymlt-gpu/mlt (AppImage). melty: a `melty` link there points at the new prefix; "
                   "in the default folder that makes it the default runtime")

    sub.add_parser("versions", help="Shotcut/MLT/movit versions found vs the tested ones")

    s = sub.add_parser("validate", help="DTD + MLT metadata checks of a project")
    s.add_argument("project", type=Path)
    s.add_argument("--strict", action="store_true", help="fail on warnings too")

    s = sub.add_parser("render", help="GPU render straight to AV1 (or HEVC) + Opus with loudness, HLG or HDR10")
    s.add_argument("project", type=Path)
    s.add_argument("out", type=Path)
    s.add_argument("--transfer", choices=("hlg", "pq"), help="HDR transfer of an HLG project's output: hlg (default) or "
                   "pq = HDR10: the HLG render is converted to PQ and gets mastering metadata + MaxCLL/MaxFALL")
    s.add_argument("--youtube", action="store_true", help="the HDR10 file tested on YouTube: --transfer pq --sdr-lut "
                   "default, AV1, measured metadata; OUT must be .mkv. Other options still apply")
    s.add_argument("--sdr-lut", metavar="default|FILE.cube|none", help="PQ in .mkv: attach an HDR-to-SDR LUT (PQ BT.2020 "
                   "in, BT.709 out), which YouTube uses for its non-HDR version (default none)")
    s.add_argument("--hdr-metadata", default="auto", metavar="auto|none|PEAK,MAXCLL,MAXFALL", help="PQ: auto (default) "
                   "measures MaxCLL/MaxFALL on the key frames; three numbers in nits set them; none leaves all of it out")
    s.add_argument("--vcodec", default="auto", help="av1_nvenc (default) or hevc_nvenc; with --transfer pq libsvtav1 "
                   "(default, on the CPU) or hevc_nvenc")
    s.add_argument("--cq", type=int, help="quality, lower is better (default 18; 16 for PQ with hevc_nvenc)")
    s.add_argument("--hlg-vcodec", default="auto", help="PQ: encoder of the HLG intermediate (default av1_nvenc, or "
                   "hevc_nvenc with --vcodec hevc_nvenc; set hevc_nvenc on a GPU without AV1 encoding)")
    s.add_argument("--hlg-cq", type=int, default=14, help="PQ: quality of the HLG intermediate (default 14)")
    s.add_argument("--lufs", type=float, default=-14.0, help="loudness target; pass nan to skip")
    s.add_argument("--abitrate", default="320k")
    s.add_argument("--memory-max", default="auto", help="shared memory cap of the render (systemd MemoryMax, e.g. "
                   "20G); auto = 20G, or 70%% of the RAM on machines with less than ~29 GB")
    s.add_argument("--no-autoclose", action="store_true",
                   help="render the project as is (melt then keeps every clip open: memory grows with the timeline)")
    s.add_argument("--decoder-threads", type=int, default=2, help="threads per source decoder (MLT_AVFORMAT_THREADS, "
                   "default 2); 0 = FFmpeg's default (one per core): about 10%% faster on 4K screen clips, ~60%% more memory")
    s.add_argument("--jobs", type=int, default=0, help="parallel melt workers in the video pass (default 0 = auto: "
                   "as many as fit in free GPU memory at ~2 GB and --memory-max at ~6.5 GB each, at most 3; 1 = one "
                   "melt for the whole timeline, the 0.2.0 behaviour)")
    s.add_argument("--chunk-seconds", type=float, default=30.0, help="length of the timeline pieces the workers "
                   "render (default 30; rounded to the GOP)")
    s.add_argument("--stall-seconds", type=float, default=180.0, help="stop and rerun a video melt whose frame "
                   "counter and output file have not grown for this long (default 180; 0 = wait forever). A melt "
                   "whose log reports an encoder error (e.g. NVENC 'EncodePicture failed') is stopped at once")
    s.add_argument("--retries", type=int, default=2, help="reruns of a failed, stuck or encoder-error video melt "
                   "before the render fails with its log (default 2)")
    s.add_argument("--cpu-shadows", action="store_true", help="keep rounded corners + shadow on the CPU (qtcrop and "
                   "dropshadow, slower) instead of melty's GPU filter")
    s.add_argument("--with-audio-in-video-pass", action="store_true", help="render the video pass from the full "
                   "project (0.2.0 behaviour; by default the audio tracks are left out of it, the video is the same)")
    s.add_argument("--frames", help="FIRST:LAST: render only that window of the timeline (frame numbers)")
    s.add_argument("--work", type=Path)

    s = sub.add_parser("verify", help="check a rendered file: HDR tags, colr box, HDR10 metadata, SDR LUT, frames, audio, loudness")
    s.add_argument("file", type=Path)
    s.add_argument("--project", type=Path, help="expect its frame count and transfer (HLG or SDR)")
    s.add_argument("--sdr", action="store_true")
    s.add_argument("--transfer", choices=("hlg", "pq"), default="hlg", help="what an HDR file must be (default hlg)")
    s.add_argument("--sdr-lut", action="store_true", help="PQ: fail if no LUT is attached")
    s.add_argument("--no-hdr-metadata", action="store_true", help="PQ: don't expect HDR10 metadata")

    s = sub.add_parser("sync", help="where the render's audio at T comes from in a source file")
    s.add_argument("source", type=Path)
    s.add_argument("render", type=Path)
    s.add_argument("t", type=float)
    s.add_argument("--expect", type=float, help="expected source time (src_in + t - clip start)")

    s = sub.add_parser("compare", help="tone-mapped side-by-side PNG of files at time T")
    s.add_argument("t", type=float)
    s.add_argument("out", type=Path)
    s.add_argument("files", type=Path, nargs="+")

    s = sub.add_parser("to709", help="convert an alpha HLG asset to the 709-primaries variant for the GPU path")
    s.add_argument("src", type=Path)
    s.add_argument("dst", type=Path)

    a = ap.parse_args(argv)
    if a.mlt_prefix:
        if not runtime.is_prefix(Path(a.mlt_prefix).expanduser()):
            raise SystemExit(f"--mlt-prefix {a.mlt_prefix}: no melty prefix there (expected bin/melt)")
        a.mlt_dir = a.mlt_prefix
    if a.cmd in ("verify", "sync", "compare", "to709"):
        # These run only ffmpeg/ffprobe: take them from the melty prefix if one is selected, else from PATH.
        try:
            runtime.mlt_dir(a.mlt_dir)
        except SystemExit:
            pass
    if a.cmd == "setup":
        if a.appimage:
            d = runtime.setup(a.appimage, a.into or runtime.DEFAULT_DIR.parent)
            print(f"extracted to {d}\nexport PYMLT_GPU_DIR={d}")
        else:
            into = a.into or runtime.DEFAULT_PREFIX_PARENT
            d = (runtime.setup_prefix(a.prefix_tarball, into) if a.prefix_tarball
                 else runtime.setup_melty(a.melty_version, into))
            print(f"melty in {d}")
            if into.expanduser().resolve() == runtime.DEFAULT_PREFIX_PARENT.resolve():
                print(f"default runtime: {runtime.DEFAULT_MELTY} -> {d.name} (PYMLT_GPU_PREFIX/PYMLT_GPU_DIR still win)")
            else:
                print(f"export PYMLT_GPU_PREFIX={d}")
        print(runtime.versions(d))
    elif a.cmd == "versions":
        d = runtime.mlt_dir(a.mlt_dir)
        got = runtime.versions(d)
        if "melty" in got:
            print(f"melty    {got['melty']} ({d}); tested {runtime.MELTY_TESTED}")
        for k, v in runtime.TESTED.items():
            if k == "shotcut" and runtime.is_prefix(d):
                continue
            print(f"{k:8s} found {got.get(k, '?'):10s} tested {v}{'' if got.get(k) == v else '  <- untested'}")
    elif a.cmd == "validate":
        d = None
        try:
            d = runtime.metadata_dir(runtime.mlt_dir(a.mlt_dir))
        except SystemExit as e:
            print(f"WARN  {e}")
        rep = validate(a.project, d)
        for w in rep.warnings:
            print("WARN ", w)
        for e in rep.errors:
            print("ERROR", e)
        print(f"{a.project}: {len(rep.errors)} errors, {len(rep.warnings)} warnings (DTD {'ok' if rep.dtd_ok else 'FAILED'})")
        return 1 if rep.errors or (a.strict and rep.warnings) else 0
    elif a.cmd == "render":
        lufs = None if a.lufs != a.lufs else a.lufs
        if a.youtube and a.transfer == "hlg":
            ap.error("--youtube is --transfer pq; drop --transfer hlg")
        try:
            enc = Encode(vcodec=a.vcodec, cq=a.cq, lufs=lufs, abitrate=a.abitrate, memory_max=a.memory_max,
                         autoclose=not a.no_autoclose, gpu_shadows=not a.cpu_shadows,
                         decoder_threads=a.decoder_threads, jobs=a.jobs,
                         chunk_seconds=a.chunk_seconds, stall_seconds=a.stall_seconds, retries=a.retries,
                         video_only=not a.with_audio_in_video_pass,
                         transfer=a.transfer or ("pq" if a.youtube else "hlg"),
                         sdr_lut=a.sdr_lut or ("default" if a.youtube else "none"),
                         hdr_metadata=a.hdr_metadata, hlg_vcodec=a.hlg_vcodec, hlg_cq=a.hlg_cq)
        except ValueError as e:
            ap.error(str(e))
        out = render(a.project, a.out, a.mlt_dir, enc, work=a.work,
                     frames=tuple(int(x) for x in a.frames.split(":")) if a.frames else None,
                     log=lambda *m: print(*m, flush=True))
        n, hlg = project_frames(a.project)
        if a.frames:
            f0, f1 = (int(x) for x in a.frames.split(":"))
            n = f1 - f0 + 1
        return _verify(out, n, enc.transfer if hlg else "sdr", enc.sdr_lut != "none", enc.hdr_metadata != "none")
    elif a.cmd == "verify":
        n, hlg = project_frames(a.project) if a.project else (None, not a.sdr)
        return _verify(a.file, n, a.transfer if hlg else "sdr", a.sdr_lut, not a.no_hdr_metadata)
    elif a.cmd == "sync":
        got, corr = verify.audio_source_time(a.source, a.render, a.t)
        msg = f"render t={a.t} <- source t={got:.4f} (corr {corr:.3f})"
        if a.expect is not None:
            d = (got - a.expect) * 1000
            msg += f", offset {d:+.1f} ms {'OK' if abs(d) < 5 else 'OUT OF SYNC'}"
            print(msg)
            return 0 if abs(d) < 5 else 1
        print(msg)
    elif a.cmd == "compare":
        print(verify.side_by_side(a.files, a.t, a.out))
    elif a.cmd == "to709":
        to709(a.src, a.dst)
    return 0


def _verify(path: Path, frames: int | None, transfer: str, lut: bool = False, metadata: bool = True) -> int:
    probs = verify.check_tags(path, frames, transfer=transfer)
    if transfer == "pq":
        found, more = verify.check_hdr10(path, lut, metadata)
        print(f"{path}: {found}")
        probs += more
    audio = verify.check_audio(path)
    probs += audio
    if "no audio stream" not in audio:
        i, peak = loudness(path)
        print(f"{path}: loudness {i} LUFS, peak {peak} dBFS")
    for p in probs:
        print("PROBLEM", p)
    print("OK" if not probs else f"{len(probs)} problem(s)")
    return 1 if probs else 0


if __name__ == "__main__":
    sys.exit(main())
