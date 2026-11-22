"""Claim extraction, clock alignment, and conservative evidence checks."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import median
from typing import Optional

from .records import Row, load_records_dir

HEADER_RE = re.compile(
    r"(?is)^\s*(synthetic|fictional|confidential|internal use|header)\b"
)
SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9])")
TIME_RE = re.compile(
    r"(?P<approx>about|around|approximately|roughly|~)?\s*"
    r"(?P<h>\d{1,2}):(?P<m>\d{2})(?::(?P<s>\d{2}))?",
    re.I,
)
SPEED_RE = re.compile(r"(\d+(?:\.\d+)?)\s*mph", re.I)
POSTED_RE = re.compile(r"(?:posted|zone)\s+(\d+(?:\.\d+)?)", re.I)
DURATION_RE = re.compile(
    r"(?:roughly|about|around|approximately)?\s*(\d+(?:\.\d+)?)\s*(minutes?|mins?|seconds?|secs?)",
    re.I,
)
DATE_RE = re.compile(r"\b(20\d{2}-\d{2}-\d{2})\b")

STRONG_SIGS = {"911", "on_scene", "dispatched", "stop_lot"}


@dataclass
class Atom:
    kind: str
    value: object
    approx: bool = False


@dataclass
class Claim:
    text: str
    atoms: list[Atom] = field(default_factory=list)


def report_date(text: str) -> Optional[datetime]:
    m = DATE_RE.search(text)
    if not m:
        return None
    return datetime.strptime(m.group(1), "%Y-%m-%d")


def split_claims(report: str) -> list[str]:
    parts = []
    for para in report.replace("\r\n", "\n").split("\n"):
        para = para.strip()
        if not para:
            continue
        for sent in SENTENCE_SPLIT.split(para):
            s = sent.strip()
            if not s:
                continue
            if HEADER_RE.match(s):
                continue
            if s.lower().startswith("incident ") and len(s) < 80:
                continue
            parts.append(s.rstrip())
    return parts


def extract_atoms(text: str) -> list[Atom]:
    atoms: list[Atom] = []
    for m in TIME_RE.finditer(text):
        h, mi = int(m.group("h")), int(m.group("m"))
        sec = int(m.group("s") or 0)
        approx = bool(m.group("approx"))
        atoms.append(Atom("time", (h, mi, sec), approx=approx))
    for m in SPEED_RE.finditer(text):
        atoms.append(Atom("speed", float(m.group(1))))
    for m in POSTED_RE.finditer(text):
        atoms.append(Atom("zone", float(m.group(1))))
    low = text.lower()
    if re.search(r"\b911\b", low):
        atoms.append(Atom("event", "911"))
    if re.search(r"on scene", low):
        atoms.append(Atom("event", "on_scene"))
    if re.search(r"\b(stop|stopped|pulled in|pulling in|lot)\b", low):
        atoms.append(Atom("event", "stop_lot"))
    if re.search(r"\b(only|sole|single)\b.*\b(car|vehicle)\b|\b(car|vehicle)\b.*\b(only|alone)\b", low):
        atoms.append(Atom("only_vehicle", True))
    if "after" in low and re.search(r"\bminutes?|\bseconds?|\bmins?\b|\bsecs?\b", low):
        dm = DURATION_RE.search(text)
        if dm:
            n = float(dm.group(1))
            unit = dm.group(2).lower()
            secs = n * 60 if unit.startswith("m") else n
            approx = bool(re.search(r"roughly|about|around|approximately", text, re.I))
            rel_event = "stop_lot" if re.search(r"after the stop|after (the )?stop", low) else None
            atoms.append(Atom("duration_after", (secs, rel_event), approx=approx))
    return atoms


def row_instant(r: Row) -> Optional[datetime]:
    """Comparable timestamp: local wall clock, never mixed with real UTC."""
    if r.local is not None and r.local.year != 1900:
        return r.local.replace(tzinfo=timezone.utc)
    return None


def apply_offset(t: Optional[datetime], delta: timedelta) -> Optional[datetime]:
    if t is None:
        return None
    return t + delta


def align_clocks(rows: list[Row]) -> dict[str, timedelta]:
    """Offsets that map each file's native times onto a shared reference clock."""
    by_file: dict[str, list[Row]] = {}
    for r in rows:
        by_file.setdefault(r.file, []).append(r)

    # Bodycam: spoken wall-clock vs cue start
    for fname, items in by_file.items():
        if all(r.precision != "rel" for r in items):
            continue
        spoken = []
        for r in items:
            if r.rel_seconds is None:
                continue
            for m in TIME_RE.finditer(r.text):
                h, mi, s = int(m.group("h")), int(m.group("m")), int(m.group("s") or 0)
                base = next((x.local for x in rows if x.local and x.local.year != 1900), None)
                if base is None:
                    continue
                wall = base.replace(hour=h, minute=mi, second=s, microsecond=0)
                spoken.append(wall - timedelta(seconds=r.rel_seconds))
        if spoken:
            origin = spoken[0]
            for r in items:
                if r.rel_seconds is not None:
                    r.local = origin + timedelta(seconds=r.rel_seconds)
                    r.utc = None
                    r.precision = "sec"

    files = list(by_file)
    pair_offsets: dict[tuple[str, str], list[float]] = {}
    for i, fa in enumerate(files):
        for fb in files[i + 1 :]:
            sa = {}
            sb = {}
            for r in by_file[fa]:
                for sig in r.signatures & STRONG_SIGS:
                    sa.setdefault(sig, []).append(r)
            for r in by_file[fb]:
                for sig in r.signatures & STRONG_SIGS:
                    sb.setdefault(sig, []).append(r)
            for sig in STRONG_SIGS:
                la, lb = sa.get(sig, []), sb.get(sig, [])
                if len(la) == 1 and len(lb) == 1:
                    ta, tb = row_instant(la[0]), row_instant(lb[0])
                    if ta is None or tb is None:
                        continue
                    # minute precision → extra uncertainty handled later
                    pair_offsets.setdefault((fa, fb), []).append((ta - tb).total_seconds())

    # Keep a pair only if deltas agree
    agreed: dict[tuple[str, str], float] = {}
    for pair, deltas in pair_offsets.items():
        if not deltas:
            continue
        if max(deltas) - min(deltas) > 90:
            continue
        agreed[pair] = median(deltas)

    # Map everything toward a reference file that has minute-or-better local officer notes
    ref = None
    for fname, items in by_file.items():
        if any("Author" in r.fields or "author" in r.fields for r in items):
            ref = fname
            break
    if ref is None and files:
        ref = files[0]

    offsets = {f: timedelta(0) for f in files}
    if ref is None:
        return {}

    changed = True
    while changed:
        changed = False
        for (fa, fb), d_ab in agreed.items():
            # t_a = t_b + d_ab  (because ta - tb)
            # offset is added to native time to reach ref
            # want aligned_a = native_a + off_a
            if fa == ref and fb in offsets:
                # native_a + 0 = native_b + off_b  => off_b = d_ab
                new = timedelta(seconds=d_ab)
                if offsets[fb] != new and offsets[fb] == timedelta(0):
                    offsets[fb] = new
                    changed = True
            if fb == ref and fa in offsets:
                new = timedelta(seconds=-d_ab)
                if offsets[fa] != new and offsets[fa] == timedelta(0):
                    offsets[fa] = new
                    changed = True
        # propagate through chains
        for (fa, fb), d_ab in agreed.items():
            if offsets[fa] != timedelta(0) or fa == ref:
                cand = offsets[fa] + timedelta(seconds=d_ab)
                # aligned_a = na+off_a; aligned_b = nb+off_b; na-nb=d_ab so off_b = off_a + d_ab
                if fb != ref and offsets[fb] == timedelta(0) and fa != fb:
                    offsets[fb] = cand
                    changed = True
            if offsets[fb] != timedelta(0) or fb == ref:
                cand = offsets[fb] - timedelta(seconds=d_ab)
                if fa != ref and offsets[fa] == timedelta(0):
                    offsets[fa] = cand
                    changed = True

    # Files that never joined the graph stay unaligned (offset None)
    connected = {ref}
    for (fa, fb) in agreed:
        if fa in connected:
            connected.add(fb)
        if fb in connected:
            connected.add(fa)
    # flood
    grew = True
    while grew:
        grew = False
        for (fa, fb) in agreed:
            if fa in connected and fb not in connected:
                connected.add(fb)
                grew = True
            if fb in connected and fa not in connected:
                connected.add(fa)
                grew = True

    result = {}
    for f in files:
        if f in connected:
            result[f] = offsets[f]
    return result


def aligned_time(r: Row, offsets: dict[str, timedelta]) -> Optional[datetime]:
    if r.file not in offsets:
        return None
    t = row_instant(r)
    if t is None:
        return None
    return t + offsets[r.file]


def claim_times(claim: Claim, default_date: Optional[datetime], offsets_rows: list[Row]) -> list[tuple[datetime, bool, int]]:
    """Report-clock wall times. Returns (datetime, approx, uncertainty_sec)."""
    out = []
    base = default_date or datetime(2026, 1, 1)
    for atom in claim.atoms:
        if atom.kind != "time":
            continue
        h, mi, s = atom.value
        local = base.replace(hour=h, minute=mi, second=s, microsecond=0)
        utc = local.replace(tzinfo=timezone.utc)
        unc = 30 if s == 0 else 0
        out.append((utc, atom.approx, unc))
    return out


def quote_from(row: Row, needles: list[str]) -> str:
    raw = row.raw
    for n in needles:
        if n and n in raw:
            return n
    stripped = raw.strip()
    if stripped and len(stripped) <= 280:
        return stripped
    for line in raw.splitlines():
        if line.strip():
            return line.strip()[:240]
    return raw[:240]


def verify_quote(row: Row, quote: str) -> bool:
    return bool(quote) and quote in row.raw


def relevant_rows(claim: Claim, rows: list[Row]) -> list[Row]:
    keys = []
    low = claim.text.lower()
    for atom in claim.atoms:
        if atom.kind == "event":
            keys.append(str(atom.value))
        if atom.kind == "speed":
            keys.append(f"speed_{int(atom.value)}")
        if atom.kind == "only_vehicle":
            keys.append("only")
    scored = []
    for r in rows:
        score = 0
        blob = r.blob.lower()
        for k in keys:
            if k in r.signatures or k.replace("_", " ") in blob:
                score += 3
        for word in re.findall(r"[a-z0-9]{4,}", low):
            if word in blob:
                score += 1
        if score:
            scored.append((score, r.file, r.row, r))
    scored.sort(key=lambda x: (-x[0], x[1], x[2]))
    return [x[-1] for x in scored[:40]] or list(rows)


def speed_of(r: Row) -> Optional[float]:
    for k in ("speed_mph", "speed", "mph"):
        if k in r.fields:
            try:
                return float(r.fields[k])
            except (TypeError, ValueError):
                return None
    m = SPEED_RE.search(r.blob)
    return float(m.group(1)) if m else None


def zone_of(r: Row) -> Optional[float]:
    for k in ("zone_mph", "zone", "limit"):
        if k in r.fields:
            try:
                return float(r.fields[k])
            except (TypeError, ValueError):
                return None
    m = POSTED_RE.search(r.blob)
    return float(m.group(1)) if m else None


@dataclass
class Evidence:
    status: str  # support | contradict | none
    row: Optional[Row] = None
    quote: str = ""
    kind: str = ""


def _source_rank(r: Row) -> int:
    return {"vtt": 0, "json": 1, "csv": 2}.get(r.source, 9)


def eval_speed(atom: Atom, rows: list[Row]) -> Evidence:
    want = float(atom.value)
    supports = []
    for r in rows:
        sp = speed_of(r)
        if sp is not None and abs(sp - want) < 0.51:
            supports.append(r)
        elif re.search(rf"\b{int(want)}\b", r.blob) and re.search(r"mph|\bin a\b|speed", r.blob, re.I):
            supports.append(r)
    if supports:
        supports.sort(key=lambda r: (_source_rank(r), r.file, r.row))
        r = supports[0]
        q = quote_from(r, [r.text.strip(), r.raw.strip(), str(int(want))])
        return Evidence("support", r, q, kind="speed")
    return Evidence("none", kind="speed")


def eval_zone(atom: Atom, rows: list[Row]) -> Evidence:
    want = float(atom.value)
    for r in rows:
        z = zone_of(r)
        if z is not None and abs(z - want) < 0.51:
            return Evidence("support", r, quote_from(r, [r.raw.strip(), str(int(want))]), kind="zone")
        if re.search(rf"\bin a {int(want)}\b|\bposted {int(want)}\b|\b{int(want)} zone\b", r.blob, re.I):
            return Evidence("support", r, quote_from(r, [r.raw.strip(), str(int(want))]), kind="zone")
    return Evidence("none", kind="zone")


def eval_event(atom: Atom, rows: list[Row], offsets: dict[str, timedelta]) -> Evidence:
    sig = str(atom.value)
    hits = [r for r in rows if sig in r.signatures]
    if not hits:
        # textual fallback
        pats = {
            "911": r"\b911\b|911_call",
            "on_scene": r"on[_\s-]?scene",
            "stop_lot": r"\b(lot|stopped|pulling in|pulled in)\b",
        }
        pat = pats.get(sig)
        if pat:
            hits = [r for r in rows if re.search(pat, r.blob, re.I)]
    if hits:
        hits.sort(key=lambda r: (_source_rank(r), r.file, r.row))
        r = hits[0]
        return Evidence("support", r, quote_from(r, [r.raw.strip(), r.text.strip()[:160], sig]), kind="event")
    return Evidence("none", kind="event")


def eval_time(
    claim: Claim,
    rows: list[Row],
    offsets: dict[str, timedelta],
    default_date: Optional[datetime],
) -> Evidence:
    times = claim_times(claim, default_date, rows)
    if not times:
        return Evidence("none")
    # Which event does this time attach to?
    events = [a.value for a in claim.atoms if a.kind == "event"]
    candidates = rows
    if events:
        focused = [r for r in rows if any(e in r.signatures for e in events)]
        if focused:
            candidates = focused
    best_support = None
    best_delta = None
    best_contradict = None
    for t_claim, approx, unc in times:
        window_ok = 180 if approx else 59
        window_conflict = 300 if approx else 150
        for r in candidates:
            tr = aligned_time(r, offsets)
            if tr is None:
                continue
            extra = 30 if r.precision == "min" else 0
            delta = abs((tr - t_claim).total_seconds())
            if delta <= window_ok + unc + extra:
                q = quote_from(r, [r.raw.strip(), r.text.strip()])
                if best_delta is None or delta < best_delta:
                    best_delta = delta
                    best_support = Evidence("support", r, q, kind="time")
            elif delta > window_conflict + unc + extra:
                if events and any(e in r.signatures for e in events):
                    best_contradict = Evidence("contradict", r, quote_from(r, [r.raw.strip()]), kind="time")
    if best_support:
        return best_support
    if best_contradict:
        return best_contradict
    return Evidence("none", kind="time")


def eval_duration(
    atom: Atom,
    rows: list[Row],
    offsets: dict[str, timedelta],
) -> Evidence:
    secs, rel = atom.value
    on_scene = [r for r in rows if "on_scene" in r.signatures]
    stop = [r for r in rows if (rel or "stop_lot") in r.signatures]
    if not on_scene or not stop:
        return Evidence("none")
    # need aligned times
    pairs = []
    for a in on_scene:
        ta = aligned_time(a, offsets)
        if ta is None:
            continue
        for b in stop:
            tb = aligned_time(b, offsets)
            if tb is None:
                continue
            pairs.append((abs((ta - tb).total_seconds()), a.file, a.row, a, b))
    if not pairs:
        return Evidence("none")
    pairs.sort(key=lambda x: (x[0], x[1], x[2]))
    delta, _, _, a, b = pairs[0]
    tol = max(90.0, 0.5 * secs) if atom.approx else max(45.0, 0.25 * secs)
    q = quote_from(a, [])
    if abs(delta - secs) <= tol:
        return Evidence("support", a, q, kind="duration_after")
    if abs(delta - secs) > max(180.0, secs):
        return Evidence("contradict", a, q, kind="duration_after")
    return Evidence("none", kind="duration_after")


def eval_only_vehicle(rows: list[Row]) -> Evidence:
    for r in rows:
        if re.search(r"\b(only|sole|single|alone)\b.{0,40}\b(car|vehicle|lane)\b", r.blob, re.I):
            return Evidence("support", r, quote_from(r, []), kind="only_vehicle")
    return Evidence("none", kind="only_vehicle")


def decide(claim: Claim, evs: list[Evidence]) -> tuple[str, Optional[Evidence]]:
    supports = [e for e in evs if e.status == "support"]
    contrad = [e for e in evs if e.status == "contradict"]
    by_kind = {e.kind: e for e in evs if e.kind}
    if not claim.atoms:
        return "not_checkable", None
    if contrad and not supports:
        return "conflict", contrad[0]
    if contrad and supports:
        return "not_settled", None
    kinds = {a.kind for a in claim.atoms}

    def cite():
        speed_e = by_kind.get("speed")
        if (
            speed_e
            and speed_e.status == "support"
            and speed_e.row is not None
            and speed_e.row.source == "vtt"
        ):
            return speed_e
        for pref in ("duration_after", "event", "time", "speed", "zone", "only_vehicle"):
            e = by_kind.get(pref)
            if e and e.status == "support":
                return e
        return supports[0] if supports else None

    if "duration_after" in kinds:
        d = by_kind.get("duration_after")
        if d and d.status == "support":
            return "match", cite()
        if d and d.status == "contradict":
            return "conflict", d
        return "not_settled", None
    if "only_vehicle" in kinds and kinds <= {"only_vehicle", "time"}:
        o = by_kind.get("only_vehicle")
        if o and o.status == "support":
            return "match", o
        return "not_checkable", None
    if supports:
        return "match", cite()
    if not kinds:
        return "not_checkable", None
    if kinds <= {"only_vehicle"}:
        return "not_checkable", None
    return "not_settled", None


def evaluate_claim(
    text: str,
    rows: list[Row],
    offsets: dict[str, timedelta],
    default_date: Optional[datetime],
) -> dict:
    claim = Claim(text=text, atoms=extract_atoms(text))
    rel = relevant_rows(claim, rows)
    evs: list[Evidence] = []
    for atom in claim.atoms:
        if atom.kind == "speed":
            evs.append(eval_speed(atom, rel if rel else rows))
        elif atom.kind == "zone":
            evs.append(eval_zone(atom, rows))
        elif atom.kind == "event":
            evs.append(eval_event(atom, rows, offsets))
        elif atom.kind == "duration_after":
            evs.append(eval_duration(atom, rows, offsets))
        elif atom.kind == "only_vehicle":
            evs.append(eval_only_vehicle(rows))
    # time last so event signatures are known
    if any(a.kind == "time" for a in claim.atoms):
        evs.append(eval_time(claim, rows, offsets, default_date))

    finding, ev = decide(claim, evs)
    out = {"claim": text, "finding": finding}
    if finding in ("match", "conflict") and ev and ev.row:
        quote = ev.quote
        if not verify_quote(ev.row, quote):
            # downgrade
            return {"claim": text, "finding": "not_settled"}
        out["cite"] = {"file": ev.row.file, "row": ev.row.row}
        out["quote"] = quote
    return out


def run(report_path: Path, records_dir: Path) -> dict:
    report = read_report(report_path)
    d0 = report_date(report)
    rows = load_records_dir(records_dir, default_date=d0)
    offsets = align_clocks(rows)
    claims = split_claims(report)
    findings = [evaluate_claim(c, rows, offsets, d0) for c in claims]
    return {"findings": findings}


def read_report(path: Path) -> str:
    data = path.read_bytes()
    for enc in ("utf-8-sig", "cp1252", "utf-16"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1", errors="replace")


def dumps(obj: dict) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=2) + "\n"
