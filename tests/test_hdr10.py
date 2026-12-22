"""HDR10 output: options, LUT, light levels, the mdcv/clli writer and the OBU/SEI readers. No GPU or ffmpeg needed."""
import struct
from pathlib import Path

import pytest

from pymlt_gpu import Project, cli, hdr10
from pymlt_gpu import render as R
from pymlt_gpu.hdr10 import HdrMetadata
from pymlt_gpu.render import Encode, check_target

MD = HdrMetadata(1000, 788, 98)


# ---- options

def test_defaults_stay_hlg():
    e = Encode()
    assert (e.transfer, e.vcodec, e.cq, e.sdr_lut) == ("hlg", "av1_nvenc", 18, "none")
    check_target(e, Path("x.mp4"), hlg=False)     # SDR projects still render


def test_pq_defaults_and_intermediate():
    e = Encode(transfer="pq")
    assert (e.vcodec, e.cq, e.hdr_metadata, e.sdr_lut) == ("libsvtav1", 18, "auto", "none")
    i = e.intermediate()
    assert (i.transfer, i.vcodec, i.cq) == ("hlg", "av1_nvenc", 14)
    assert i.memory_max == e.memory_max
    h = Encode(transfer="pq", vcodec="hevc_nvenc", hdr_metadata="1000,400,120", sdr_lut="default")
    assert h.cq == 16 and h.intermediate().vcodec == "hevc_nvenc"
    assert h.hdr_metadata == HdrMetadata(1000, 400, 120)
    assert Encode(transfer="pq", hlg_vcodec="hevc_nvenc").intermediate().vcodec == "hevc_nvenc"


def test_youtube_preset():
    e = Encode.youtube(cq=20)
    assert (e.transfer, e.vcodec, e.cq, e.hdr_metadata, e.sdr_lut) == ("pq", "libsvtav1", 20, "auto", "default")


@pytest.mark.parametrize("kw, msg", [
    ({"transfer": "sdr"}, "expected hlg or pq"),
    ({"sdr_lut": "default"}, "needs --transfer pq"),
    ({"hdr_metadata": "none"}, "needs --transfer pq"),
    ({"vcodec": "libsvtav1"}, "only for --transfer pq"),
    ({"transfer": "pq", "vcodec": "av1_nvenc"}, "leaves the HDR metadata out"),
    ({"transfer": "pq", "hdr_metadata": "1000,400"}, "PEAK,MAXCLL,MAXFALL"),
    ({"transfer": "pq", "hdr_metadata": "1000,100,400"}, "MaxFALL <= MaxCLL"),
    ({"transfer": "pq", "sdr_lut": "/nonexistent.cube"}, "nonexistent.cube"),
])
def test_bad_options(kw, msg):
    with pytest.raises(ValueError, match=msg):
        Encode(**kw)


def test_targets():
    pq, lut = Encode(transfer="pq"), Encode.youtube()
    for name in ("a.mkv", "a.mp4", "a.MKV"):
        check_target(pq, Path(name), True)
    check_target(lut, Path("a.mkv"), True)
    with pytest.raises(SystemExit, match=r"needs an \.mkv output.*attachment.*Use \.mkv"):
        check_target(lut, Path("a.mp4"), True)
    with pytest.raises(SystemExit, match="needs an HLG project"):
        check_target(pq, Path("a.mkv"), False)
    with pytest.raises(SystemExit, match=r"\.mkv or \.mp4"):
        check_target(pq, Path("a.webm"), True)


@pytest.mark.parametrize("args, want", [
    ([], ("hlg", "av1_nvenc", 18, "none")),
    (["--transfer", "pq"], ("pq", "libsvtav1", 18, "none")),
    (["--youtube"], ("pq", "libsvtav1", 18, "default")),
    (["--youtube", "--vcodec", "hevc_nvenc", "--sdr-lut", "none"], ("pq", "hevc_nvenc", 16, "none")),
])
def test_cli_options(monkeypatch, tmp_path, args, want):
    seen, checked = [], []
    monkeypatch.setattr(cli, "render", lambda p, out, d, enc, **k: seen.append(enc) or out)
    monkeypatch.setattr(cli, "_verify", lambda *a: checked.append(a) or 0)
    p = Project()
    p.video_track("v").add("a.mov", start=0, duration=1)
    prj = p.save(tmp_path / "x.mlt")
    assert cli.main(["render", str(prj), "x.mkv", *args]) == 0
    e = seen[0]
    assert (e.transfer, e.vcodec, e.cq, e.sdr_lut) == want
    assert checked[0][1:] == (60, want[0], want[3] != "none", True)


@pytest.mark.parametrize("args", [["--youtube", "--transfer", "hlg"], ["--sdr-lut", "default"],
                                  ["--transfer", "pq", "--vcodec", "av1_nvenc"]])
def test_cli_rejects_before_rendering(monkeypatch, args):
    monkeypatch.setattr(cli, "render", lambda *a, **k: pytest.fail("rendered"))
    with pytest.raises(SystemExit) as e:
        cli.main(["render", "x.mlt", "x.mkv", *args])
    assert e.value.code == 2


def test_sdr_project_stops_before_any_work(monkeypatch, tmp_path):
    p = Project(hlg=False)
    p.video_track("v").add("a.mov", start=0, duration=1)
    monkeypatch.setattr(R.runtime, "mlt_dir", lambda *_: tmp_path)
    with pytest.raises(SystemExit, match="needs an HLG project"):
        R.render(p.save(tmp_path / "x.mlt"), tmp_path / "out.mkv", enc=Encode(transfer="pq"))
    assert not (tmp_path / ".out.work").exists()


def test_find_ffmpeg_falls_back_to_path_and_explains(monkeypatch):
    monkeypatch.setattr(hdr10.runtime, "tool", lambda n: "/melty/bin/" + n)
    monkeypatch.setattr(hdr10.shutil, "which", lambda f: f)
    monkeypatch.setattr(hdr10, "_lacks", lambda f, c: ["libsvtav1"] if "melty" in f and c == "libsvtav1" else [])
    monkeypatch.setattr(hdr10, "_metadata_problem", lambda f, c: "writes no metadata" if "melty" in f else None)
    assert hdr10.find_ffmpeg("libsvtav1") == "ffmpeg"
    assert hdr10.find_ffmpeg("hevc_nvenc") == "ffmpeg"
    assert hdr10.find_ffmpeg("hevc_nvenc", metadata=False) == "/melty/bin/ffmpeg"
    monkeypatch.setattr(hdr10.shutil, "which", lambda f: f if "melty" in f else None)
    with pytest.raises(SystemExit) as e:
        hdr10.find_ffmpeg("libsvtav1")
    assert "no libsvtav1" in str(e.value) and "ffmpeg: not found" in str(e.value) and "hevc_nvenc" in str(e.value)


def test_encode_args():
    a = hdr10.encode_args("libsvtav1", 18, 120, "p6", MD)
    assert a[a.index("-svtav1-params") + 1] == ("mastering-display=G(0.265,0.69)B(0.15,0.06)R(0.68,0.32)"
                                                "WP(0.3127,0.329)L(1000,0.005):content-light=788,98")
    assert a[a.index("-preset") + 1] == "8" and a[a.index("-color_trc") + 1] == "smpte2084"
    assert "-svtav1-params" not in hdr10.encode_args("libsvtav1", 18, 120, "p6", None)
    h = hdr10.encode_args("hevc_nvenc", 16, 120, "p6", MD)
    assert "p010le" in h[1] and h[h.index("-cq") + 1] == "16"


# ---- LUT

def test_default_lut():
    text = hdr10.default_lut()
    assert hdr10.lut_size(text) == 33
    rows = [tuple(map(float, ln.split())) for ln in text.splitlines()[4:]]
    assert rows[0] == (0, 0, 0) and rows[-1] == (1, 1, 1)
    grey = [rows[i * (33 * 33 + 33 + 1)] for i in range(33)]
    assert all(max(g) - min(g) < 2e-3 for g in grey)
    assert all(b[0] >= a[0] for a, b in zip(grey, grey[1:]))
    assert rows[24][0] > rows[24][2]                       # red runs fastest
    assert round(hdr10._tone(1) * 255) == 239               # graphics white, 203 nits
    assert hdr10._pq_to_nits(0.5806888) == pytest.approx(203, abs=.1)


@pytest.mark.parametrize("text, msg", [("0 0 0\n", "no LUT_3D_SIZE"), ("LUT_3D_SIZE 2\n0 0 0\n", "expected 2"),
                                       ("LUT_1D_SIZE 1\n0 0 0\n", "no LUT_3D_SIZE"), ("LUT_3D_SIZE 1\n0 0\n", "bad table")])
def test_broken_luts(tmp_path, text, msg):
    f = tmp_path / "x.cube"
    f.write_text(text)
    with pytest.raises(ValueError, match=msg):
        hdr10.check_lut(f)


# ---- light level

def test_frame_light():
    nits = [0.0, 100.0, 1000.0]
    assert hdr10.frame_light({1: 100000}, nits) == (100, 100)
    top, mean = hdr10.frame_light({0: 50000, 1: 49995, 2: 5}, nits)      # 5 hot pixels in 100000 don't set MaxCLL
    assert top == 100 and mean == pytest.approx(50.045)
    assert hdr10.frame_light({0: 50000, 1: 49000, 2: 1000}, nits)[0] == 1000


# ---- MP4 boxes

def box(t, *kids):
    d = b"".join(kids)
    return struct.pack(">I4s", len(d) + 8, t) + d


def mp4(codec=b"av01", moov_last=True, big_mdat=False):
    entry = box(codec, bytes(78), box(b"av1C", b"cfg!"))
    stsd = box(b"stsd", bytes(4), struct.pack(">I", 1), entry)
    trak = lambda s: box(b"trak", box(b"tkhd", bytes(20)), box(b"mdia", box(b"minf", box(b"stbl", s, box(b"stco", bytes(8))))))  # noqa: E731
    audio = trak(box(b"stsd", bytes(4), struct.pack(">I", 1), box(b"Opus", bytes(28))))
    moov = box(b"moov", box(b"mvhd", bytes(100)), audio, trak(stsd))
    mdat = struct.pack(">I4sQ", 1, b"mdat", 16 + 5) + b"video" if big_mdat else box(b"mdat", b"video")
    parts = [box(b"ftyp", b"isom"), mdat, moov]
    return b"".join(parts if moov_last else [parts[0], moov, mdat])


@pytest.mark.parametrize("codec", [b"av01", b"hvc1", b"hev1"])
@pytest.mark.parametrize("big", [False, True])
def test_add_metadata(tmp_path, codec, big):
    f = tmp_path / "x.mp4"
    before = mp4(codec, big_mdat=big)
    f.write_bytes(before)
    hdr10.add_metadata(f, MD)
    d = f.read_bytes()
    assert len(d) == len(before) + 44
    cut = before.index(b"moov") - 4
    assert d[:cut] == before[:cut]                          # nothing before moov moves

    def path(d, s, e, names):
        for t, p, n in hdr10._boxes(d, s, e):
            if t == names[0]:
                if len(names) == 1:
                    return p, n
                r = path(d, p + (16 if t == b"stsd" else 8), p + n, names[1:])
                if r:
                    return r
    p, n = path(d, 0 if not big else cut, len(d), [b"moov", b"trak", b"mdia", b"minf", b"stbl", b"stsd", codec])
    kids = [(t, d[q + 8:q + m]) for t, q, m in hdr10._boxes(d, p + 86, p + n)]
    assert [t for t, _ in kids] == [b"av1C", b"mdcv", b"clli"]
    assert struct.unpack(">8H2I", kids[1][1]) == (13250, 34500, 7500, 3000, 34000, 16000, 15635, 16450, 10000000, 50)
    assert struct.unpack(">2H", kids[2][1]) == (788, 98)
    assert path(d, cut, len(d), [b"moov", b"trak", b"mdia", b"minf", b"stbl", b"stco"])       # siblings still parse
    with pytest.raises(ValueError, match="already has HDR metadata"):
        hdr10.add_metadata(f, MD)


def test_add_metadata_refuses(tmp_path):
    f = tmp_path / "x.mp4"
    for data, msg in ((mp4(moov_last=False), "not the last box"), (mp4(b"avc1"), "no AV1 or HEVC")):
        f.write_bytes(data)
        with pytest.raises(ValueError, match=msg):
            hdr10.add_metadata(f, MD)
        assert f.read_bytes() == data


# ---- bitstream readers

def obu(t, payload, ext=False, size=True):
    n, leb = len(payload), b""
    while size:
        leb += bytes([n & 127 | (128 if n > 127 else 0)])
        n >>= 7
        if not n:
            break
    return bytes([t << 3 | (4 if ext else 0) | (2 if size else 0)]) + (b"\0" if ext else b"") + leb + payload


def test_av1_metadata_types():
    d = obu(2, b"") + obu(1, bytes(12)) + obu(5, b"\x02" + bytes(24)) + obu(5, b"\x01" + bytes(5), ext=True)
    d += obu(6, b"\x2a" * 300)                              # a frame longer than one leb128 byte can say
    assert hdr10.av1_metadata_types(d) == {1, 2}
    assert hdr10.av1_metadata_types(d + obu(5, b"\x04zz", size=False)) == {1, 2, 4}
    assert hdr10.av1_metadata_types(obu(2, b"") + obu(6, b"\x2a\x02\x01")) == set()


def test_hevc_sei_types():
    nal = lambda t, b: b"\0\0\0\1" + bytes([t << 1, 1]) + b  # noqa: E731
    sei = lambda t, p: bytes([t, len(p)]) + p  # noqa: E731
    mastering = bytes(range(1, 25))
    d = nal(32, b"vps") + nal(39, sei(137, mastering) + sei(144, b"\1\2\3\4") + b"\x80") + nal(19, b"\x89\x90" * 9)
    assert hdr10.hevc_sei_types(d) == {137, 144}
    # emulation prevention: the payload 00 00 01 .. is written 00 00 03 01 .., and must not shift the next message
    d = nal(39, bytes([144, 4]) + b"\0\0\3\1\5" + sei(137, mastering) + b"\x80")
    assert hdr10.hevc_sei_types(d) == {137, 144}
    assert hdr10.hevc_sei_types(nal(39, bytes([255, 2, 1]) + b"x\x80")) == {257}
    assert hdr10.hevc_sei_types(nal(1, sei(137, mastering))) == set()
