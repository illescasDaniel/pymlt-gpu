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
