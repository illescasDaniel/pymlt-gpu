import xml.etree.ElementTree as ET

from pymlt_gpu import Project, filters as F
from pymlt_gpu import render as R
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
    assert Encode().autoclose and Encode().decoder_threads == 2


def av_project(tmp_path):
    p = Project()
    cam = p.video_track("camera")
    cam.add("cam.mov", start=0, duration=2, filters=[F.rect(0, 0, 3840, 2160)])
    voice = p.audio_track("voice")
    voice.add("voice.wav", start=0.5, duration=1)
    (tmp_path / "edit").mkdir()
    return p.save(tmp_path / "edit" / "av.mlt")


def test_video_only_copy_blanks_audio_tracks_and_keeps_track_indices(tmp_path):
    src = av_project(tmp_path)
    orig = ET.parse(src).getroot()
    root = ET.parse(render_copy(src, tmp_path / "v.mlt", video_only=True)).getroot()
    tracks = lambda r: [(t.get("producer"), t.get("hide")) for t in r.iter("track")]  # noqa: E731
    assert tracks(root) == tracks(orig)
    assert [t.attrib for t in root.iter("transition")] == [t.attrib for t in orig.iter("transition")]
    pls = {pl.get("id"): pl for pl in root.iter("playlist")}
    hidden = [t.get("producer") for t in root.iter("track") if t.get("hide") == "video"]
    assert hidden
    for h in hidden:
        kids = [e for e in pls[h] if e.tag in ("entry", "blank")]
        assert [e.tag for e in kids] == ["blank"] and kids[0].get("length") == str(30 + 60)
    for p in root.iter("producer"):
        pr = props(p)
        if (pr.get("mlt_service") or "").startswith("avformat"):
            assert pr.get("audio_index") == "-1"
    # the video track is untouched
    vid = [t.get("producer") for t in root.iter("track") if t.get("hide") is None and t.get("producer") in pls]
    for v in vid:
        assert [e.attrib for e in pls[v] if e.tag == "entry"] == \
               [e.attrib for e in {pl.get("id"): pl for pl in orig.iter("playlist")}[v] if e.tag == "entry"]


def test_render_copy_without_autoclose(tmp_path):
    src = project(tmp_path)
    root = ET.parse(render_copy(src, tmp_path / "n.mlt", autoclose=False)).getroot()
    assert root.find(".//playlist/property[@name='autoclose']") is None
    assert root.get("root") == str(src.parent)


def test_plan_chunks_gop_aligned_contiguous_and_balanced():
    from pymlt_gpu.render import plan_chunks
    assert plan_chunks(53917, 1, 1800, 120) == [(0, 53916)]
    c = plan_chunks(53917, 3, 1800, 120)
    assert c[0] == (0, 1799) and c[-1][1] == 53916
    assert all(b[0] == a[1] + 1 for a, b in zip(c, c[1:]))
    assert all((x[1] - x[0] + 1) % 120 == 0 for x in c[:-1])
    small = plan_chunks(1500, 3, 1800, 120)     # short edits still give every worker pieces
    assert len(small) >= 3 and small[-1][1] == 1499
    assert plan_chunks(100, 3, 1800, 120) == [(0, 99)]


def test_auto_jobs_from_free_vram(monkeypatch):
    import subprocess
    from pymlt_gpu import render as R

    def fake(free):
        return lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout=f"{free}\n", stderr="")
    for free, want in ((6473, 3), (20000, 3), (4500, 2), (3000, 1), (1500, 1)):
        monkeypatch.setattr(R.subprocess, "run", fake(free))
        assert R.auto_jobs(log=lambda *_: None) == want

    def missing(*a, **k):
        raise FileNotFoundError("nvidia-smi")
    monkeypatch.setattr(R.subprocess, "run", missing)
    assert R.auto_jobs(log=lambda *_: None) == 1
    assert R.Encode().jobs == 0  # auto by default


def test_auto_jobs_respects_memory_cap(monkeypatch):
    import subprocess
    from pymlt_gpu import render as R
    monkeypatch.setattr(R.subprocess, "run",
                        lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout="20000\n", stderr=""))
    quiet = lambda *_: None  # noqa: E731
    assert R.auto_jobs(quiet, "20G") == 3
    assert R.auto_jobs(quiet, "14G") == 2
    assert R.auto_jobs(quiet, "8G") == 1
    assert R.auto_jobs(quiet, "infinity") == 3


def test_default_memory_max_from_ram():
    G = 2**30
    assert R.default_memory_max(64 * G) == "20G"
    assert R.default_memory_max(32 * G) == "20G"      # 22.4G >= 20G: unchanged on the 32 GB laptop
    assert R.default_memory_max(16 * G) == "11G"      # 1 worker at ~6.5 GB each
    assert R.auto_jobs.__defaults__[1] == "20G"
    assert Encode(memory_max="12G").memory_max == "12G"
    assert Encode().memory_max.endswith("G")


def test_default_memory_max_unreadable(tmp_path):
    assert R._mem_total(tmp_path / "missing") is None
    (tmp_path / "meminfo").write_text("MemTotal:       16000000 kB\n")
    assert R._mem_total(tmp_path / "meminfo") == 16000000 * 1024
