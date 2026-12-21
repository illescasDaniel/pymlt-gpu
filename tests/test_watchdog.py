"""The video pass never waits forever on a melt: encoder errors, stalls and crashes are stopped and retried.

melt is replaced by tests/fake_melt.py (see its modes); ffprobe's frame count by the number fake_melt writes."""
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from pymlt_gpu import render as R
from pymlt_gpu.render import Encode, LogWatch, Piece

FAKE = Path(__file__).with_name("fake_melt.py")
QUIET = lambda *_: None  # noqa: E731


class FakeMelt:
    """popen_melt stand-in: the mode of each start comes from plan[output file name][attempt], default "ok"."""

    def __init__(self, plan=None, frames=None):
        self.plan, self.frames, self.starts, self.procs = plan or {}, frames, [], []

    def __call__(self, d, args, slice_unit=None, memory_max=None, env_extra=None, **kw):
        out = next(a.split("avformat:", 1)[1] for a in args if a.startswith("0=avformat:"))
        kv = dict(a.split("=", 1) for a in args if a.startswith(("in=", "out=")))
        n = int(kv["out"]) - int(kv["in"]) + 1 if kv else self.frames
        name = Path(out).name
        k = sum(s == name for s in self.starts)
        modes = self.plan.get(name, [])
        self.starts.append(name)
        p = subprocess.Popen([sys.executable, str(FAKE), modes[k] if k < len(modes) else "ok", out, str(n)], **kw)
        self.procs.append(p)
        return p

    def all_gone(self):
        return all(p.poll() is not None for p in self.procs)


def fake_count(path):
    try:
        return int(Path(path).read_text())
    except (OSError, ValueError):
        return -1


@pytest.fixture
def fast(monkeypatch):
    monkeypatch.setattr(R, "POLL_SECONDS", 0.05)
    monkeypatch.setattr(R, "KILL_GRACE", 1.0)
    monkeypatch.setattr(R, "RETRY_DELAY", 0.0)
    monkeypatch.setattr(R, "count_frames", fake_count)
    monkeypatch.setattr(R.runtime, "memory_slice", lambda *a, **k: None)


def pieces(tmp_path, n=3, size=10):
    return [Piece((i * size, i * size + size - 1), size, tmp_path / f"{i:04d}.mp4", tmp_path / f"{i:04d}.log",
                  f"piece {i}") for i in range(n)]


def enc(**kw):
    return Encode(memory_max="1G", **{"stall_seconds": 1.0, "retries": 2, **kw})


def run(tmp_path, monkeypatch, plan, jobs=2, **kw):
    melt = FakeMelt(plan)
    monkeypatch.setattr(R.runtime, "popen_melt", melt)
    ps = pieces(tmp_path)
    lines = []
    t0 = time.time()
    try:
        R.run_pieces(Path("/nowhere"), Path("x.mlt"), ps, enc(**kw), False, jobs, None, lines.append)
    finally:
        dt = time.time() - t0
        assert melt.all_gone(), "a melt was left running"
    return melt, ps, lines, dt


def test_all_ok_starts_each_piece_once(tmp_path, monkeypatch, fast):
    melt, ps, lines, _ = run(tmp_path, monkeypatch, {})
    assert sorted(melt.starts) == [p.out.name for p in ps]
    assert all(fake_count(p.out) == 10 for p in ps)
    assert not list(tmp_path.glob("*.attempt*"))


def test_encoder_error_is_stopped_and_retried(tmp_path, monkeypatch, fast):
    # melt goes on printing frames after the error, so only the log tells: no stall needed
    melt, ps, lines, dt = run(tmp_path, monkeypatch, {"0001.mp4": ["encode_error"]}, stall_seconds=0)
    assert melt.starts.count("0001.mp4") == 2
    assert fake_count(ps[1].out) == 10
    kept = tmp_path / "0001.attempt1.log"
    assert "EncodePicture failed" in kept.read_text()
    assert any("encoder error" in m and "EncodePicture failed!: unsupported device (2)" in m and "retry 1/2" in m
               for m in lines)
    assert dt < 10


def test_stall_is_stopped_and_retried(tmp_path, monkeypatch, fast):
    melt, ps, lines, dt = run(tmp_path, monkeypatch, {"0000.mp4": ["hang"], "0002.mp4": ["hang", "hang"]})
    assert melt.starts.count("0000.mp4") == 2 and melt.starts.count("0002.mp4") == 3
    assert all(fake_count(p.out) == 10 for p in ps)
    assert any("no progress for" in m and "last frame 3" in m for m in lines)
    assert (tmp_path / "0002.attempt2.log").exists()
    assert dt < 15


def test_melt_that_ignores_sigterm_is_killed(tmp_path, monkeypatch, fast):
    melt, ps, _, _ = run(tmp_path, monkeypatch, {"0001.mp4": ["deaf"]})
    assert melt.starts.count("0001.mp4") == 2
    assert fake_count(ps[1].out) == 10


def test_crash_and_short_output_are_retried(tmp_path, monkeypatch, fast):
    melt, ps, lines, _ = run(tmp_path, monkeypatch, {"0000.mp4": ["crash"], "0001.mp4": ["short"]})
    assert melt.starts.count("0000.mp4") == 2 and melt.starts.count("0001.mp4") == 2
    assert any("rc 1, -1/10 frames" in m for m in lines)
    assert any("rc 0, 9/10 frames" in m for m in lines)


def test_gives_up_loudly_with_the_log_path(tmp_path, monkeypatch, fast):
    with pytest.raises(SystemExit) as e:
        run(tmp_path, monkeypatch, {"0001.mp4": ["encode_error"] * 3}, jobs=3)
    msg = str(e.value)
    assert "piece 1 failed after 3 attempt(s)" in msg and "EncodePicture failed" in msg
    assert str(tmp_path / "0001.log") in msg
    assert str(tmp_path / "0001.attempt1.log") in msg and str(tmp_path / "0001.attempt2.log") in msg
    assert "EncodePicture failed" in (tmp_path / "0001.log").read_text()


def test_retries_zero_fails_on_first_stall(tmp_path, monkeypatch, fast):
    with pytest.raises(SystemExit, match="failed after 1 attempt"):
        run(tmp_path, monkeypatch, {"0000.mp4": ["hang"]}, retries=0)


def test_single_melt_path_is_watched_too(tmp_path, monkeypatch, fast):
    melt = FakeMelt({"video.mp4": ["hang", "hang", "hang"]}, frames=50)
    monkeypatch.setattr(R.runtime, "popen_melt", melt)
    with pytest.raises(SystemExit) as e:
        R.video_pass(Path("/nowhere"), Path("x.mlt"), tmp_path / "video.mp4", 50, False, enc(jobs=1), tmp_path,
                     None, 60.0, QUIET)
    assert "video render failed after 3 attempt(s)" in str(e.value)
    assert str(tmp_path / "melt-video.log") in str(e.value)
    assert melt.all_gone()


def test_video_pass_joins_after_a_retry(tmp_path, monkeypatch, fast):
    melt = FakeMelt({"0001.mp4": ["encode_error"]})
    monkeypatch.setattr(R.runtime, "popen_melt", melt)
    real_run = subprocess.run

    def fake_ffmpeg(cmd, *a, **k):  # the concat join: the sum of the pieces' frames
        if "concat" in cmd:
            lst = Path(cmd[cmd.index("-i") + 1]).read_text().splitlines()
            Path(cmd[-1]).write_text(str(sum(fake_count(ln[6:-1]) for ln in lst)))
            return subprocess.CompletedProcess(cmd, 0)
        return real_run(cmd, *a, **k)
    monkeypatch.setattr(R.subprocess, "run", fake_ffmpeg)
    R.video_pass(Path("/nowhere"), Path("x.mlt"), tmp_path / "video.mp4", 600, False,
                 enc(jobs=2, chunk_seconds=2.0, gop=60), tmp_path, None, 60.0, QUIET)
    assert fake_count(tmp_path / "video.mp4") == 600
    assert melt.starts.count("0001.mp4") == 2
    assert melt.all_gone()


def test_log_watch_reads_progress_and_errors_across_reads(tmp_path):
    log = tmp_path / "x.log"
    w = LogWatch(log)
    w.poll()  # no file yet
    assert w.frame == -1 and w.error is None
    with open(log, "w") as f:
        f.write("Current Frame:          1, percentage: 0\rCurrent Frame:         12, percentage: 1\r[av1_nvenc @ 0x1] Encode")
        f.flush()
        w.poll()
        assert w.frame == 12 and w.error is None
        f.write("Picture failed!: unsupported device (2): \nCurrent Frame:         13, percentage: 1\r")
        f.flush()
        w.poll()
    assert w.frame == 13
    assert w.error == "[av1_nvenc @ 0x1] EncodePicture failed!: unsupported device (2):"


def test_defaults():
    e = Encode()
    assert e.stall_seconds == 180.0 and e.retries == 2


def test_stop_melt_gives_up_on_an_unkillable_process(monkeypatch):
    class Stuck:
        pid = os.getpid()
        poll = staticmethod(lambda: None)
        terminate = kill = staticmethod(lambda: None)

        @staticmethod
        def wait(timeout):
            raise subprocess.TimeoutExpired("melt", timeout)
    lines = []
    assert R.stop_melt(Stuck(), lines.append, grace=0.01) is False
    assert "not waiting for it" in lines[0]
