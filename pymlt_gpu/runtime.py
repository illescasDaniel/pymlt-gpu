"""Find and run melt: from a melty prefix (built from source) or from the official Shotcut AppImage.

Distribution MLT packages may not have a working GPU (movit) path; these two do.

- A melty prefix (melt, MLT, movit, Qt and FFmpeg with NVENC, built from pinned sources,
  https://github.com/illescasDaniel/melty): `pymlt-gpu setup` downloads the tested release, checks its sha256 and
  unpacks it into ~/.local/share/pymlt-gpu, where the `melty` link makes it the default runtime (no variable needed).
  `setup --prefix-tarball` does the same with a tarball you have. Layout: bin/melt. Its bin/ffmpeg and bin/ffprobe are then used for the join, the Opus mux, the loudness
  measurement and verify too, so the whole render runs on one pinned stack.
- The Shotcut AppImage: extract it once (`pymlt-gpu setup --appimage ...`) and point PYMLT_GPU_DIR at the extracted
  `squashfs-root`, or pass --mlt-dir. Layout: usr/bin/bin/melt. ffmpeg/ffprobe then come from PATH.

Order: --mlt-prefix, --mlt-dir, PYMLT_GPU_PREFIX, PYMLT_GPU_DIR, ~/.local/share/pymlt-gpu/melty (set by `setup`),
~/.local/share/pymlt-gpu/mlt/squashfs-root (the AppImage); each may name either layout.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import urllib.request
from pathlib import Path

DEFAULT_DIR = Path.home() / ".local/share/pymlt-gpu/mlt/squashfs-root"
DEFAULT_PREFIX_PARENT = Path.home() / ".local/share/pymlt-gpu"
DEFAULT_MELTY = DEFAULT_PREFIX_PARENT / "melty"  # link to the melty prefix `setup` installed last
TESTED = {"shotcut": "26.11.15", "mlt": "7.43.0", "movit": "8.0.3"}
MELTY_TESTED = "v0.1.1"  # the melty release `setup` downloads by default
MELTY_REPO = "illescasDaniel/melty"

# The melty prefix whose ffmpeg/ffprobe tool() returns: set by mlt_dir() when it resolves one.
_tools_prefix: Path | None = None


def is_prefix(d: Path) -> bool:
    """A melty prefix (bin/melt), as opposed to an extracted AppImage (usr/bin/bin/melt)."""
    return (d / "bin/melt").exists() and not (d / "usr/bin/bin/melt").exists()


def mlt_dir(explicit: str | Path | None = None) -> Path:
    global _tools_prefix
    d = explicit or os.environ.get("PYMLT_GPU_PREFIX") or os.environ.get("PYMLT_GPU_DIR")
    d = Path(d).expanduser() if d else (DEFAULT_MELTY if is_prefix(DEFAULT_MELTY) else DEFAULT_DIR)
    if is_prefix(d):
        _tools_prefix = d
        return d
    if not (d / "usr/bin/bin/melt").exists():
        raise SystemExit(f"no melty prefix (bin/melt) or extracted Shotcut AppImage (usr/bin/bin/melt) at {d}. "
                         "Run `pymlt-gpu setup` (downloads melty), or set PYMLT_GPU_PREFIX or PYMLT_GPU_DIR.")
    _tools_prefix = None
    return d


def tool(name: str) -> str:
    """ffmpeg/ffprobe: the melty prefix's when one is in use (resolved by mlt_dir, or PYMLT_GPU_PREFIX), else PATH's."""
    p = _tools_prefix
    if p is None and os.environ.get("PYMLT_GPU_PREFIX"):
        e = Path(os.environ["PYMLT_GPU_PREFIX"]).expanduser()
        p = e if is_prefix(e) else None
    if p is not None and (p / "bin" / name).exists():
        return str(p / "bin" / name)
    return name


def melt_env(d: Path) -> dict:
    env = dict(os.environ)
    if is_prefix(d):
        # melty's MLT is RELOCATABLE: it finds lib/mlt-7, share/mlt-7 and share/movit from bin/melt's own location
        # (and ignores MLT_REPOSITORY/MLT_MOVIT_PATH); its ELF files carry RUNPATH $ORIGIN, so no LD_LIBRARY_PATH.
        if os.environ.get("PYMLT_GPU_MLT_MODULES"):
            raise SystemExit("PYMLT_GPU_MLT_MODULES works only with the AppImage: a melty prefix's melt ignores "
                             "MLT_REPOSITORY (build the module into the prefix instead)")
        for k in ("MLT_REPOSITORY", "MLT_MOVIT_PATH", "QML2_IMPORT_PATH", "FREI0R_PATH", "LADSPA_PATH"):
            env.pop(k, None)
        env.update({
            "PATH": f"{d / 'bin'}:{env.get('PATH', '')}",
            "MLT_DATA": str(d / "share/mlt-7"), "MLT_PROFILES_PATH": str(d / "share/mlt-7/profiles"),
            "QT_PLUGIN_PATH": str(d / "lib/qt6/plugins"),
        })
    else:
        b = d / "usr/bin"
        env.update({
            "PATH": f"{b / 'bin'}:{env.get('PATH', '')}",
            "LD_LIBRARY_PATH": f"{b / 'lib'}:{env.get('LD_LIBRARY_PATH', '')}",
            "MLT_REPOSITORY": str(b / "lib/mlt-7"), "MLT_DATA": str(b / "share/mlt-7"),
            "MLT_PROFILES_PATH": str(b / "share/mlt-7/profiles"), "MLT_MOVIT_PATH": str(b / "share/movit"),
            "FREI0R_PATH": str(b / "lib/frei0r-1"), "LADSPA_PATH": str(b / "lib/ladspa"),
            "QT_PLUGIN_PATH": str(b / "lib/qt6"), "QML2_IMPORT_PATH": str(b / "lib/qml"),
        })
        # A folder of MLT modules to use instead of the AppImage's (e.g. its modules symlinked plus a patched
        # libmltqt6.so built for the same Qt); the metadata (MLT_DATA) stays the AppImage's.
        if os.environ.get("PYMLT_GPU_MLT_MODULES"):
            env["MLT_REPOSITORY"] = os.environ["PYMLT_GPU_MLT_MODULES"]
    # Wayland gives movit a GLSL ES context in which its resample shader fails to compile on NVIDIA
    # ("reserved word sample"); XWayland/GLX gives desktop GL, which works.
    env.setdefault("QT_QPA_PLATFORM", "xcb")
    return env


def melt_cmd(d: Path) -> list[str]:
    return [str(d / "bin/melt")] if is_prefix(d) else [str(d / "usr/bin/bin/melt")]


def metadata_dir(d: Path) -> Path:
    return d / "share/mlt-7" if is_prefix(d) else d / "usr/bin/share/mlt-7"


def run_melt(d: Path, args: list[str], memory_max: str | None = None, env_extra: dict | None = None,
             **kw) -> subprocess.CompletedProcess:
    """Run melt; with memory_max (e.g. "20G") inside a systemd user scope so a runaway render can't take the desktop.
    env_extra adds variables to melt's environment (e.g. MLT_AVFORMAT_THREADS)."""
    cmd = melt_cmd(d) + args
    if memory_max and shutil.which("systemd-run"):
        cmd = ["systemd-run", "--user", "--scope", "-q", "-p", f"MemoryMax={memory_max}", "-p", "MemorySwapMax=0"] + cmd
    env = melt_env(d)
    env.update(env_extra or {})
    return subprocess.run(cmd, env=env, **kw)


def memory_slice(name: str, memory_max: str) -> str | None:
    """A systemd user slice capped at memory_max (swap off) for several melt processes to share, or None without
    systemd. One cap for all the parallel workers of a render, so N workers can't take N times the cap."""
    if not shutil.which("systemd-run") or not shutil.which("systemctl"):
        return None
    unit = f"{name}.slice"
    r = subprocess.run(["systemctl", "--user", "set-property", "--runtime", unit, f"MemoryMax={memory_max}",
                        "MemorySwapMax=0"], capture_output=True, text=True)
    return unit if r.returncode == 0 else None


def slice_memory_peak(unit: str | None) -> float | None:
    """Peak memory (GB) of everything that ran in the slice since it was created, if cgroup v2 reports it."""
    if not unit:
        return None
    r = subprocess.run(["systemctl", "--user", "show", unit, "-p", "MemoryPeak", "--value"], capture_output=True,
                       text=True)
    v = r.stdout.strip()
    return int(v) / 1024**3 if v.isdigit() else None


def popen_melt(d: Path, args: list[str], slice_unit: str | None = None, memory_max: str | None = None,
               env_extra: dict | None = None, **kw) -> subprocess.Popen:
    """Start melt without waiting: in `slice_unit` (shared cap, see memory_slice) or in its own scope capped at
    memory_max, like run_melt."""
    cmd = melt_cmd(d) + args
    if slice_unit:
        cmd = ["systemd-run", "--user", "--scope", "-q", f"--slice={slice_unit}"] + cmd
    elif memory_max and shutil.which("systemd-run"):
        cmd = ["systemd-run", "--user", "--scope", "-q", "-p", f"MemoryMax={memory_max}", "-p", "MemorySwapMax=0"] + cmd
    env = melt_env(d)
    env.update(env_extra or {})
    return subprocess.Popen(cmd, env=env, **kw)


def setup(appimage: Path, into: Path) -> Path:
    """Extract the AppImage into `into` (creates into/squashfs-root)."""
    into.mkdir(parents=True, exist_ok=True)
    subprocess.run([str(appimage.resolve()), "--appimage-extract"], cwd=into, check=True, stdout=subprocess.DEVNULL)
    d = into / "squashfs-root"
    mlt_dir(d)
    return d


def setup_prefix(tarball: Path, into: Path, link: bool = True) -> Path:
    """Unpack a melty release tarball (melty-<version>-linux-x86_64.tar.zst) into `into`; returns the prefix
    (into/melty-<version>-linux-x86_64). With `link`, into/melty then points at it, which makes it the default
    runtime when `into` is DEFAULT_PREFIX_PARENT. Needs tar with zstd support."""
    into.mkdir(parents=True, exist_ok=True)
    top = subprocess.run(["tar", "-tf", str(tarball)], capture_output=True, text=True, check=True).stdout
    name = top.splitlines()[0].split("/")[0]
    subprocess.run(["tar", "-xf", str(tarball.resolve()), "-C", str(into)], check=True)
    d = into / name
    if not is_prefix(d):
        raise SystemExit(f"{tarball} did not unpack to a melty prefix (no {d}/bin/melt)")
    if link:
        return setup_prefix_link(d)
    mlt_dir(d)
    return d


def _fetch(url: str, dest: Path) -> None:
    req = urllib.request.Request(url, headers={"User-Agent": "pymlt-gpu"})
    with urllib.request.urlopen(req, timeout=60) as r, open(dest, "wb") as f:
        shutil.copyfileobj(r, f, 1 << 20)


def melty_latest() -> str:
    """Tag of the latest melty release on GitHub."""
    req = urllib.request.Request(f"https://api.github.com/repos/{MELTY_REPO}/releases/latest",
                                 headers={"User-Agent": "pymlt-gpu", "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)["tag_name"]


def setup_melty(version: str = MELTY_TESTED, into: Path = DEFAULT_PREFIX_PARENT) -> Path:
    """Download melty release `version` (a tag such as v0.1.0, or "latest") from GitHub, check it against the
    release's SHA256SUMS, unpack it into `into` and link into/melty to it. Returns the prefix."""
    tag = melty_latest() if version == "latest" else version
    name = f"melty-{tag}-linux-x86_64.tar.zst"
    base = f"https://github.com/{MELTY_REPO}/releases/download/{tag}"
    into.mkdir(parents=True, exist_ok=True)
    if is_prefix(into / name.removesuffix(".tar.zst")):
        d = into / name.removesuffix(".tar.zst")
        print(f"melty {tag} is already in {d}")
        return setup_prefix_link(d)
    sums, part = into / f".melty-{tag}-SHA256SUMS", into / f".{name}.part"
    try:
        _fetch(f"{base}/melty-{tag}-SHA256SUMS", sums)
        want = next((ln.split()[0] for ln in sums.read_text().splitlines() if ln.split()[-1:] == [name]), None)
        if want is None:
            raise SystemExit(f"melty {tag}: {name} is not in its SHA256SUMS")
        print(f"downloading {base}/{name}")
        _fetch(f"{base}/{name}", part)
        h = hashlib.sha256()
        with open(part, "rb") as fh:
            for block in iter(lambda: fh.read(1 << 20), b""):
                h.update(block)
        if h.hexdigest() != want:
            raise SystemExit(f"melty {tag}: sha256 mismatch for {name} (got {h.hexdigest()}, want {want})")
        return setup_prefix(part, into)
    finally:
        for tmp in (sums, part):
            if tmp.exists():
                tmp.unlink()


def setup_prefix_link(d: Path) -> Path:
    """Point d.parent/melty at the prefix d (atomically) and use it."""
    tmp = d.parent / ".melty.tmp"
    if tmp.is_symlink() or tmp.exists():
        tmp.unlink()
    tmp.symlink_to(d.name)
    os.replace(tmp, d.parent / "melty")  # atomic: a render starting now sees the old or the new prefix
    mlt_dir(d)
    return d


def versions(d: Path) -> dict:
    out = {}
    desktop = d / "shotcut.desktop"
    if desktop.exists():
        for line in desktop.read_text().splitlines():
            if line.startswith("X-AppImage-Version="):
                out["shotcut"] = line.split("=", 1)[1].split(".glibc")[0]
    if is_prefix(d) and (d / "VERSION").exists():
        first = (d / "VERSION").read_text().splitlines()[:1]
        if first:
            out["melty"] = first[0].replace("melty", "").strip()
    r = run_melt(d, ["--version"], capture_output=True, text=True)
    first = (r.stdout or r.stderr).splitlines()[:1]
    if first:
        out["mlt"] = first[0].replace("melt", "").strip()
    libs = sorted((d / ("lib" if is_prefix(d) else "usr/bin/lib")).glob("libmovit.so.*.*.*"))
    if libs:
        out["movit"] = libs[-1].name.split("libmovit.so.")[1]
    return out
