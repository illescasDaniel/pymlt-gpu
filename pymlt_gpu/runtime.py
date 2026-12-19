"""Find and run the melt bundled in the official Shotcut AppImage.

Distribution MLT packages may not have a working GPU (movit) path; the AppImage's does. Extract it once:
    pymlt-gpu setup --appimage ~/Applications/Shotcut.AppImage --into ~/.local/share/pymlt-gpu/mlt
then point PYMLT_GPU_DIR at the extracted `squashfs-root` (setup prints the export line), or pass --mlt-dir.
"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

DEFAULT_DIR = Path.home() / ".local/share/pymlt-gpu/mlt/squashfs-root"
TESTED = {"shotcut": "26.11.15", "mlt": "7.43.0", "movit": "8.0.3"}


def mlt_dir(explicit: str | Path | None = None) -> Path:
    d = Path(explicit or os.environ.get("PYMLT_GPU_DIR") or DEFAULT_DIR).expanduser()
    if not (d / "usr/bin/bin/melt").exists():
        raise SystemExit(f"no extracted Shotcut AppImage at {d} (expected usr/bin/bin/melt). "
                         "Run `pymlt-gpu setup --appimage <Shotcut.AppImage>` or set PYMLT_GPU_DIR.")
    return d


def melt_env(d: Path) -> dict:
    b = d / "usr/bin"
    env = dict(os.environ)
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
    return [str(d / "usr/bin/bin/melt")]


def metadata_dir(d: Path) -> Path:
    return d / "usr/bin/share/mlt-7"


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


def versions(d: Path) -> dict:
    out = {}
    desktop = d / "shotcut.desktop"
    if desktop.exists():
        for line in desktop.read_text().splitlines():
            if line.startswith("X-AppImage-Version="):
                out["shotcut"] = line.split("=", 1)[1].split(".glibc")[0]
    r = run_melt(d, ["--version"], capture_output=True, text=True)
    first = (r.stdout or r.stderr).splitlines()[:1]
    if first:
        out["mlt"] = first[0].replace("melt", "").strip()
    libs = sorted((d / "usr/bin/lib").glob("libmovit.so.*.*.*"))
    if libs:
        out["movit"] = libs[-1].name.split("libmovit.so.")[1]
    return out
