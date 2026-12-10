import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from shotcut_hdr import Project, VoiceCut, filters as F
from shotcut_hdr.project import RNNOISE_LATENCY_FRAMES, cp_db
from shotcut_hdr.validate import check_value, dtd_path, validate


def build():
    p = Project()
    cam = p.video_track("camera")
    cam.add("cam.mov", start=0, duration=2, src_in=1.0, filters=[F.rect(0, 0, 3840, 2160)])
    cam.add("cam.mov", start=2, duration=2, src_in=5.0, filters=[F.rect(0, 0, 3840, 2160)])
    p.video_track("titles").add("t.png", start=0.5, duration=1, image=True, filters=[F.graphics_white()])
    p.voice_track("voice", [VoiceCut("cam.mov", 0, 2, 1.0), VoiceCut("cam.mov", 2, 4, 5.0)])
    return p, ET.fromstring(p.to_xml())


def test_producers_start_at_zero_and_entries_carry_the_cut():
    p, root = build()
    assert all(pr.get("in") == "0" for pr in root.iter("producer"))
    entries = [e for pl in root.iter("playlist") if pl.get("id") == "pl-camera" for e in pl.iter("entry")]
    assert [e.get("in") for e in entries] == [str(p.frames(1.0)), str(p.frames(5.0))]


def test_avformat_producers_have_gpu_compositing_properties():
    _, root = build()
    for pr in root.iter("producer"):
        props = {x.get("name"): x.text for x in pr.findall("property")}
        if props.get("mlt_service") == "avformat-novalidate":
            assert props["eof"] == "pause" and props["seekable"] == "1" and props["shotcut:skipConvert"] == "1"


def test_shotcut_track_layout():
    _, root = build()
    tr = list(root.iter("tractor"))[0]
    props = {x.get("name"): x.text for x in tr.findall("property")}
    assert props["shotcut:processingMode"] == "Linear10GpuCpu" and props["shotcut:colorTransfer"] == "arib-std-b67"
    ov = [{x.get("name"): x.text for x in t.findall("property")} for t in tr.findall("transition")]
    ov = [t for t in ov if t["mlt_service"] == "movit.overlay"]
    assert ov[0]["a_track"] == "0" and ov[0]["disable"] == "1"
    assert all(t["a_track"] == "1" and t["disable"] == "0" for t in ov[1:])
    assert [t.get("hide") for t in tr.findall("track")][-2:] == ["video", "video"]


def test_voice_crossfade_and_rnnoise_latency():
    p, root = build()
    pl = {pl.get("id"): pl for pl in root.iter("playlist")}
    a, b = pl["pl-voice-a"], pl["pl-voice-b"]
    # second cut starts crossfade/2 + latency frames before the cut, reading crossfade/2 frames before its in-point
    blank = int(b.find("blank").get("length"))
    assert blank == p.frames(2) - 2 - RNNOISE_LATENCY_FRAMES
    assert int(b.find("entry").get("in")) == p.frames(5.0) - 2
    # first cut can't start before 0: it reads `latency` frames later instead
    assert int(a.find("entry").get("in")) == p.frames(1.0) + RNNOISE_LATENCY_FRAMES


def test_constant_power():
    assert cp_db(0, 4, True) == -60.0 and cp_db(4, 4, True) == 0.0
    assert abs(cp_db(2, 4, True) - -3.01) < 0.01 and abs(cp_db(2, 4, False) - -3.01) < 0.01


def test_overlap_is_an_error():
    p = Project()
    t = p.video_track("v")
    t.add("a.mov", 0, 2)
    t.add("b.mov", 1, 2)
    with pytest.raises(ValueError, match="overlap"):
        p.to_xml()


def test_dtd_and_value_checks(tmp_path):
    p, _ = build()
    f = p.save(tmp_path / "x.mlt")
    rep = validate(f, None)                     # DTD only (no metadata dir in CI)
    assert rep.dtd_ok, rep.errors
    assert dtd_path().exists()
    assert check_value({"type": "boolean"}, "maybe")
    assert not check_value({"type": "float", "minimum": 0}, "0=0;10=1.5")
    assert check_value({"type": "float", "maximum": 1}, "0=0;10=1.5")


def test_broken_xml_fails_dtd(tmp_path):
    p, _ = build()
    bad = p.to_xml().replace("<entry ", "<entyr ", 1).replace('<entyr producer="p1" in="60" out="179"/>',
                                                              '<entyr producer="p1" in="60" out="179"></entyr>')
    f = tmp_path / "bad.mlt"
    f.write_text(bad)
    assert not validate(f, None).dtd_ok


@pytest.mark.skipif(not __import__("os").environ.get("SHOTCUT_HDR_DIR"), reason="needs an extracted Shotcut AppImage")
def test_metadata_checks_against_real_mlt(tmp_path):
    from shotcut_hdr import runtime
    p, _ = build()
    rep = validate(p.save(tmp_path / "x.mlt"), runtime.metadata_dir(runtime.shotcut_dir()))
    assert rep.ok and not rep.warnings, rep.errors + rep.warnings
    bad = p.to_xml().replace('name="saturation"', 'name="saturaton"').replace('"movit.rect"', '"movit.rectt"', 1)
    bad = bad.replace("<property name=\"mlt_service\">movit.lift_gamma_gain</property>", "<property name=\"mlt_service\">movit.lift_gamma_gain</property><property name=\"gain_q\">1</property>", 1)
    f = tmp_path / "bad.mlt"
    f.write_text(bad)
    rep = validate(f, runtime.metadata_dir(runtime.shotcut_dir()))
    assert any("unknown property 'gain_q'" in e for e in rep.errors)
