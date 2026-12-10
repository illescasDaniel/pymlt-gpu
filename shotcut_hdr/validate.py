"""Validate an MLT XML project: the DTD (xmllint) plus every service property against MLT's per-service metadata.

Catches typos, wrong types, out-of-range values and unknown services. It does not catch semantic mistakes (a double
in-point, a render without mlt_image_format=yuv420p10): use `shotcut-hdr verify` on the output for those.
"""
from __future__ import annotations

import re
import shutil
import subprocess
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path

import yaml

# properties every service accepts (MLT core basics and Shotcut's own keys)
GENERIC = {"mlt_service", "in", "out", "length", "eof", "resource", "id", "disable", "always_active", "a_track",
           "b_track", "_loader", "_fezzik", "mlt_image_format", "xml_retain", "set.test_audio", "ttl", "seekable",
           "audio_index", "video_index", "aspect_ratio"}
GENERIC_PREFIX = ("shotcut:", "kdenlive:", "meta.", "_", "set.")
SKIP_SERVICES = {"color", "colour"}
# metadata minimums that are only UI hints: negative lift renders fine on the GPU
NO_MIN = {("movit.lift_gamma_gain", f"lift_{c}") for c in "rgb"}


@dataclass
class Report:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    dtd_ok: bool = True

    @property
    def ok(self) -> bool:
        return not self.errors


def dtd_path() -> Path:
    # MLT 7.43 ships a malformed mlt-xml.dtd (line 34: `<!ELEMENT properties property >`); this copy fixes it.
    return Path(str(resources.files("shotcut_hdr") / "data/mlt-xml.dtd"))


def load_metadata(share: Path) -> dict:
    meta = {}
    for f in share.glob("*/*.yml"):
        try:
            d = yaml.safe_load(f.read_text())
        except Exception:
            continue
        if isinstance(d, dict) and "identifier" in d and "type" in d:
            meta[(d["type"], d["identifier"])] = {p["identifier"]: p for p in d.get("parameters") or []
                                                  if isinstance(p, dict) and "identifier" in p}
    return meta


def _values(v: str) -> list[str]:
    if "=" in v and re.match(r"^[-\d:.]+[~|!$<>]?=", v):
        return [kv.split("=", 1)[1] for kv in v.split(";") if "=" in kv]
    return [v]


def check_value(p: dict, v: str) -> list[str]:
    t, errs = p.get("type"), []
    for x in (s.strip() for s in _values(v)):
        if t in ("float", "integer"):
            try:
                n = float(x) if t == "float" else int(float(x))
            except ValueError:
                if not (t == "integer" and x.lower() in ("true", "false")):
                    errs.append(f"'{x}' is not {t}")
                continue
            if "minimum" in p and n < float(p["minimum"]):
                errs.append(f"{x} < minimum {p['minimum']}")
            if "maximum" in p and n > float(p["maximum"]):
                errs.append(f"{x} > maximum {p['maximum']}")
        elif t == "boolean" and x.lower() not in ("0", "1", "true", "false", "yes", "no"):
            errs.append(f"'{x}' is not boolean")
        elif t == "rect" and not re.fullmatch(r"-?[\d.]+%?([ ,/:x]+-?[\d.]+%?){3,4}", x):
            errs.append(f"'{x}' is not a rect")
        elif t == "color" and not re.fullmatch(r"#[0-9a-fA-F]{6}([0-9a-fA-F]{2})?|0x[0-9a-fA-F]{8}|[a-z]+", x):
            errs.append(f"'{x}' is not a color")
        if "values" in p and t == "string" and x not in [str(a) for a in p["values"]]:
            errs.append(f"'{x}' not in {p['values']}")
    return errs


def validate(path: Path, share: Path | None) -> Report:
    rep = Report()
    if shutil.which("xmllint"):
        r = subprocess.run(["xmllint", "--noout", "--dtdvalid", str(dtd_path()), str(path)], capture_output=True, text=True)
        if r.returncode:
            rep.dtd_ok = False
            rep.errors += ["DTD: " + line for line in r.stderr.strip().splitlines()[:20]]
    else:
        rep.warnings.append("xmllint not found: DTD not checked")
    if share is None:
        rep.warnings.append("no MLT metadata dir: properties not checked")
        return rep
    meta = load_metadata(share)
    for el in ET.parse(path).getroot().iter():
        kind = {"producer": "producer", "filter": "filter", "transition": "transition", "chain": "producer"}.get(el.tag)
        if not kind:
            continue
        props = {p.get("name"): (p.text or "") for p in el.findall("property")}
        svc = props.get("mlt_service")
        if svc is None or svc in SKIP_SERVICES:
            continue
        where = f"{el.tag} {el.get('id') or ''} ({svc})"
        params = meta.get((kind, svc))
        if params is None:
            if svc.startswith("avfilter."):
                rep.warnings.append(f"{where}: avfilter service, parameters not checked")
            else:
                rep.errors.append(f"{where}: unknown {kind} service")
            continue
        for k, v in props.items():
            if k is None or k in GENERIC or k.startswith(GENERIC_PREFIX):
                continue
            p = params.get(k)
            if p is None:
                (rep.warnings if kind == "producer" else rep.errors).append(f"{where}: unknown property '{k}'")
                continue
            if (svc, k) in NO_MIN:
                p = dict(p, minimum=-1e30)
            for e in check_value(p, v):
                (rep.warnings if ("minimum" in e or "maximum" in e) else rep.errors).append(f"{where}: {k}: {e}")
    rep.errors, rep.warnings = sorted(set(rep.errors)), sorted(set(rep.warnings))
    return rep
