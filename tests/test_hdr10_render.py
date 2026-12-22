"""Real HDR10 renders of a 3 s HLG project (NVIDIA GPU, melty and an ffmpeg with libsvtav1; about 1 min):

    PYMLT_GPU_RENDER=1 uv run pytest tests/test_hdr10_render.py
"""
import os
import subprocess

import pytest

from pymlt_gpu import Project, filters as F, hdr10, verify
from pymlt_gpu.cli import main
from pymlt_gpu.render import Encode

pytestmark = pytest.mark.skipif(not os.environ.get("PYMLT_GPU_RENDER"), reason="PYMLT_GPU_RENDER is not set")
FRAMES = 150


@pytest.fixture(scope="module")
def project(tmp_path_factory):
    d = tmp_path_factory.mktemp("hdr10")
    src = d / "src.mov"
    # HLG grey ramp + a patch at graphics white (75 % signal), 10-bit BT.2020
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=gray:s=1280x720:r=50", "-f", "lavfi", "-i",
                    "sine=440:r=48000", "-t", "4", "-vf", "format=yuv420p10le,geq=lum='if(lt(X,640),721,64+X*0.3)':cb=512:"
                    "cr=512,setparams=color_primaries=bt2020:color_trc=arib-std-b67:colorspace=bt2020nc:range=tv",
                    "-c:v", "libx265", "-x265-params", "log-level=error", "-crf", "8", "-c:a", "pcm_s16le", str(src)], check=True)
    p = Project(1280, 720, fps=(50, 1))
    p.video_track("v").add(src, start=0, duration=3, filters=[F.rect(0, 0, 1280, 720)])
    p.audio_track("a").add(src, start=0, duration=3)
    return p.save(d / "x.mlt")


@pytest.mark.parametrize("name, args, codec, lut", [
    ("yt.mkv", ["--youtube"], "av1", True),
    ("pq.mkv", ["--transfer", "pq"], "av1", False),
    ("pq.mp4", ["--transfer", "pq"], "av1", False),
    ("hevc.mkv", ["--youtube", "--vcodec", "hevc_nvenc"], "hevc", True),
    ("hevc.mp4", ["--transfer", "pq", "--vcodec", "hevc_nvenc"], "hevc", False),
])
def test_pq(project, name, args, codec, lut):
    out = project.with_name(name)
    assert main(["render", str(project), str(out), *args]) == 0          # its own verify passes
    v = next(s for s in verify.probe(out)["streams"] if s["codec_type"] == "video")
    assert (v["codec_name"], v["color_transfer"], int(v["nb_read_packets"])) == (codec, "smpte2084", FRAMES)
    assert hdr10.stream_metadata(out, codec) == {"light", "mastering"}
    found, probs = verify.check_hdr10(out, lut=lut)
    assert not probs and ("33 points" in found) == lut
    code = verify.mean_rgb(out, 1, (100, 300, 64, 64))[1] / 1023
    assert hdr10._pq_to_nits(code) == pytest.approx(203, rel=.04)         # graphics white is where it should be
    # verify catches a wrong expectation
    assert main(["verify", str(out)]) == 1
    if not lut:
        assert main(["verify", str(out), "--transfer", "pq", "--sdr-lut"]) == 1


def test_hlg_is_unchanged(project):
    out = project.with_name("hlg.mp4")
    assert main(["render", str(project), str(out)]) == 0
    v = next(s for s in verify.probe(out)["streams"] if s["codec_type"] == "video")
    assert (v["codec_name"], v["color_transfer"]) == ("av1", "arib-std-b67")
    assert hdr10.stream_metadata(out, "av1") == set() and Encode().transfer == "hlg"
    assert main(["verify", str(out), "--transfer", "pq"]) == 1
