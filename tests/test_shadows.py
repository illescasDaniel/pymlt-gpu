import xml.etree.ElementTree as ET

import pytest

from pymlt_gpu import Project, filters as F, shadows
from pymlt_gpu.render import render_copy

UHD = {"width": 3840, "height": 2160, "pix_fmt": "yuv420p10le", "sample_aspect_ratio": "1:1"}
RECT = (1200, 120, 2520, 1418)


def card(*r, before=(), after=()):
    return [*before, F.rect(*r), F.rounded_corners(*r, 24), F.drop_shadow(), *after]


def convert(tmp_path, filters, info=UHD, media="a.mov"):
    p = Project()
    p.video_track("v").add(media, start=0, duration=1, filters=filters)
    root = ET.parse(p.save(tmp_path / "x.mlt")).getroot()
    log = []
    n = shadows.to_gpu(root, log.append, probe=lambda path: info)
    services = [f.find("property[@name='mlt_service']").text for f in root.iter("filter")]
    return n, services, root, log


def test_the_pair_becomes_one_gpu_filter(tmp_path):
    n, services, root, log = convert(tmp_path, card(*RECT, after=[F.opacity_fade(60, 10)]))
    assert n == 1 and services == ["movit.rect", "movit.rounded_shadow", "movit.opacity"]
    f = root.findall(".//filter")[1]
    got = {q.get("name"): q.text for q in f.findall("property")}
    assert got.pop("in", "0") == "0" and got.pop("out", "59")
    assert got == {"rect": "1200 120 2520 1418 1", "radius": "0.0169", "shadow_color": "#8c000000", "shadow_radius": "45",
                   "shadow_x": "0", "shadow_y": "24", "mlt_service": "movit.rounded_shadow"}
    assert log == ["rounded corners + shadow on the GPU: 1 layer(s)"]


def test_a_cropped_and_graded_camera_is_replaced(tmp_path):
    before = [F.crop(left=480, right=480), F.lift_gamma_gain(gain=1.1), F.saturation(1.2)]
    assert convert(tmp_path, card(120, 1320, 960, 720, before=before))[0] == 1


@pytest.mark.parametrize("why, filters, info", [
    ("transparency", card(*RECT), {**UHD, "pix_fmt": "yuva444p10le"}),
    ("transparency", card(*RECT), {**UHD, "pix_fmt": "rgba"}),
    ("transparency", card(*RECT), {**UHD, "pix_fmt": "pal8"}),
    ("transparency", card(*RECT), {**UHD, "tags": {"alpha_mode": "1"}}),
    ("rotated", card(*RECT), {**UHD, "side_data_list": [{"rotation": -90}]}),
    ("doesn't fill", card(*RECT), {**UHD, "width": 2880}),
    ("can't read", card(*RECT), None),
    ("another filter", card(*RECT, before=[F.opacity(0.5)]), UHD),
    ("no movit.rect", card(*RECT)[1:], UHD),
    ("no movit.rect", [F.rect(0, 0, 3840, 2160), *card(*RECT)[1:]], UHD),
    ("translucent", [F.rect(*RECT, opacity=0.5), F.Filter("qtcrop", {"rect": "1200 120 2520 1418 0.5"}), F.drop_shadow()],
     UHD),
    ("animated", [F.rect(*RECT), F.Filter("qtcrop", {"rect": "0=0 0 9 9 1;9=1 1 9 9 1"}), F.drop_shadow()], UHD),
    ("circle", [F.rect(*RECT), F.Filter("qtcrop", {"rect": "1200 120 2520 1418 1", "circle": "1"}), F.drop_shadow()], UHD),
])
def test_other_layers_stay_on_the_cpu(tmp_path, why, filters, info):
    n, services, _, log = convert(tmp_path, filters, info)
    assert n == 0 and services == [f.service for f in filters]
    assert len(log) == 1 and why in log[0]


def test_render_copy_changes_only_the_copy_and_only_when_asked(tmp_path, monkeypatch):
    p = Project()
    p.video_track("v").add("a.mov", start=0, duration=1, filters=card(*RECT))
    src = p.save(tmp_path / "x.mlt")
    before = src.read_bytes()
    monkeypatch.setattr(shadows, "_probe", lambda path: UHD)
    assert "dropshadow" in render_copy(src, tmp_path / "a.mlt").read_text()
    text = render_copy(src, tmp_path / "b.mlt", gpu_shadows=True, log=lambda m: None).read_text()
    assert "movit.rounded_shadow" in text and "dropshadow" not in text
    assert src.read_bytes() == before


def test_supported_needs_the_filter_in_the_runtime(tmp_path):
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin/melt").touch()
    assert not shadows.supported(tmp_path)
    (tmp_path / "share/mlt-7/movit").mkdir(parents=True)
    (tmp_path / "share/mlt-7/movit/filter_movit_rounded_shadow.yml").touch()
    assert shadows.supported(tmp_path)
