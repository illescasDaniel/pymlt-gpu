import xml.etree.ElementTree as ET

from pymlt_gpu import Project, filters as F
from pymlt_gpu.render import Encode, render_copy


def project(tmp_path):
    p = Project()
    cam = p.video_track("camera")
    cam.add("cam.mov", start=0, duration=2, filters=[F.rect(0, 0, 3840, 2160)])
    cam.add("cam.mov", start=2, duration=2, src_in=5.0)
    (tmp_path / "edit").mkdir()
    return p.save(tmp_path / "edit" / "x.mlt")


def props(el):
    return {p.get("name"): p.text for p in el.findall("property")}


def test_render_copy_autocloses_every_playlist_and_keeps_the_root(tmp_path):
    src = project(tmp_path)
    dst = render_copy(src, tmp_path / "x.render.mlt")
    root = ET.parse(dst).getroot()
    assert root.get("root") == str(src.parent)
    pls = list(root.iter("playlist"))
    assert pls and all(props(pl).get("autoclose") == "1" for pl in pls)
    # nothing else changes: same producers, entries and tractor
    orig = ET.parse(src).getroot()
    assert [e.attrib for e in root.iter("entry")] == [e.attrib for e in orig.iter("entry")]
    assert [p.attrib for p in root.iter("producer")] == [p.attrib for p in orig.iter("producer")]
    assert ET.parse(src).getroot().find(".//playlist/property[@name='autoclose']") is None  # source untouched


def test_render_copy_keeps_an_explicit_root_and_does_not_duplicate(tmp_path):
    src = project(tmp_path)
    t = ET.parse(src)
    t.getroot().set("root", "/media")
    pl = next(t.getroot().iter("playlist"))
    e = ET.SubElement(pl, "property", name="autoclose")
    e.text = "0"
    t.write(src)
    root = ET.parse(render_copy(src, tmp_path / "y.mlt")).getroot()
    assert root.get("root") == "/media"
    pl = next(root.iter("playlist"))
    assert [p.text for p in pl.findall("property") if p.get("name") == "autoclose"] == ["1"]


def test_defaults_bound_memory():
    assert Encode().autoclose and Encode().decoder_threads is None
