"""runtime: melty prefix vs AppImage layout, and where ffmpeg/ffprobe come from."""
from pathlib import Path

import pytest

from pymlt_gpu import runtime


def _touch(p: Path) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("")
    p.chmod(0o755)


@pytest.fixture
def prefix(tmp_path):
    d = tmp_path / "melty"
    for f in ("bin/melt", "bin/ffmpeg", "bin/ffprobe"):
        _touch(d / f)
    return d


@pytest.fixture
def appimage(tmp_path):
    d = tmp_path / "squashfs-root"
    _touch(d / "usr/bin/bin/melt")
    return d


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for k in ("PYMLT_GPU_PREFIX", "PYMLT_GPU_DIR", "PYMLT_GPU_MLT_MODULES"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(runtime, "_tools_prefix", None)


def test_prefix_layout(prefix):
    d = runtime.mlt_dir(prefix)
    assert runtime.is_prefix(d)
    assert runtime.melt_cmd(d) == [str(prefix / "bin/melt")]
    assert runtime.metadata_dir(d) == prefix / "share/mlt-7"
    env = runtime.melt_env(d)
    assert env["MLT_DATA"] == str(prefix / "share/mlt-7")
    assert env["QT_PLUGIN_PATH"] == str(prefix / "lib/qt6/plugins")
    assert "MLT_REPOSITORY" not in env and env["QT_QPA_PLATFORM"] == "xcb"
    assert runtime.tool("ffmpeg") == str(prefix / "bin/ffmpeg")
    assert runtime.tool("ffprobe") == str(prefix / "bin/ffprobe")


def test_appimage_layout_uses_path_ffmpeg(appimage):
    d = runtime.mlt_dir(appimage)
    assert not runtime.is_prefix(d)
    assert runtime.melt_cmd(d) == [str(appimage / "usr/bin/bin/melt")]
    assert runtime.melt_env(d)["MLT_REPOSITORY"] == str(appimage / "usr/bin/lib/mlt-7")
    assert runtime.tool("ffmpeg") == "ffmpeg"


def test_env_prefix_wins_over_dir(monkeypatch, prefix, appimage):
    monkeypatch.setenv("PYMLT_GPU_DIR", str(appimage))
    monkeypatch.setenv("PYMLT_GPU_PREFIX", str(prefix))
    assert runtime.mlt_dir() == prefix
    monkeypatch.setattr(runtime, "_tools_prefix", None)
    assert runtime.tool("ffmpeg") == str(prefix / "bin/ffmpeg")  # verify without a render


def test_modules_overlay_refused_on_prefix(monkeypatch, prefix):
    monkeypatch.setenv("PYMLT_GPU_MLT_MODULES", "/x")
    with pytest.raises(SystemExit):
        runtime.melt_env(runtime.mlt_dir(prefix))


def test_nothing_there(tmp_path):
    with pytest.raises(SystemExit):
        runtime.mlt_dir(tmp_path)


def _melty_tarball(tmp_path, tag="v9.9.9"):
    """A fake melty release: melty-<tag>-linux-x86_64.tar.zst (gzip inside; tar -xf detects it) + its SHA256SUMS."""
    import hashlib
    import tarfile
    src = tmp_path / "src" / f"melty-{tag}-linux-x86_64"
    for f in ("bin/melt", "bin/ffmpeg", "bin/ffprobe"):
        _touch(src / f)
    (src / "VERSION").write_text(f"melty {tag}\n")
    tb = tmp_path / f"melty-{tag}-linux-x86_64.tar.zst"
    with tarfile.open(tb, "w:gz") as t:
        t.add(src, arcname=src.name)
    sums = f"{hashlib.sha256(tb.read_bytes()).hexdigest()}  {tb.name}\n"
    return tb, sums


@pytest.fixture
def home(monkeypatch, tmp_path):
    """Point the default install folders at a temporary one."""
    parent = tmp_path / "share"
    monkeypatch.setattr(runtime, "DEFAULT_PREFIX_PARENT", parent)
    monkeypatch.setattr(runtime, "DEFAULT_MELTY", parent / "melty")
    monkeypatch.setattr(runtime, "DEFAULT_DIR", parent / "mlt/squashfs-root")
    return parent


def _fake_fetch(monkeypatch, tb, sums):
    def fetch(url, dest):
        if url.endswith("SHA256SUMS"):
            dest.write_text(sums)
        else:
            dest.write_bytes(tb.read_bytes())
    monkeypatch.setattr(runtime, "_fetch", fetch)


def test_setup_melty_links_default(monkeypatch, tmp_path, home):
    tb, sums = _melty_tarball(tmp_path)
    _fake_fetch(monkeypatch, tb, sums)
    d = runtime.setup_melty("v9.9.9", home)
    assert d == home / "melty-v9.9.9-linux-x86_64"
    assert (home / "melty").resolve() == d.resolve()
    assert not [p for p in home.iterdir() if p.name.startswith(".")]  # no .part / SHA256SUMS left
    monkeypatch.setattr(runtime, "_tools_prefix", None)
    assert runtime.mlt_dir() == home / "melty"  # no variable needed
    assert runtime.tool("ffmpeg") == str(home / "melty/bin/ffmpeg")


def test_setup_melty_bad_checksum(monkeypatch, tmp_path, home):
    tb, _ = _melty_tarball(tmp_path)
    _fake_fetch(monkeypatch, tb, f"{'0' * 64}  {tb.name}\n")
    with pytest.raises(SystemExit, match="sha256 mismatch"):
        runtime.setup_melty("v9.9.9", home)
    assert not (home / "melty").exists() and not list(home.glob("melty-*"))


def test_setup_melty_relinks_to_new_version(monkeypatch, tmp_path, home):
    for tag in ("v1.0.0", "v1.1.0"):
        tb, sums = _melty_tarball(tmp_path / tag, tag)
        _fake_fetch(monkeypatch, tb, sums)
        runtime.setup_melty(tag, home)
    assert (home / "melty").resolve().name == "melty-v1.1.0-linux-x86_64"


def test_env_wins_over_installed_melty(monkeypatch, tmp_path, home, appimage):
    tb, sums = _melty_tarball(tmp_path)
    _fake_fetch(monkeypatch, tb, sums)
    runtime.setup_melty("v9.9.9", home)
    monkeypatch.setenv("PYMLT_GPU_DIR", str(appimage))
    assert runtime.mlt_dir() == appimage
