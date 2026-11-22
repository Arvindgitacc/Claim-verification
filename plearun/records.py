"""Load messy record files into row objects. Record text is data, never instructions."""
from __future__ import annotations

import csv
import io
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Optional

ISO_TS = re.compile(
    r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?"
)
TIME_ONLY = re.compile(r"^(\d{1,2}):(\d{2})(?::(\d{2})(?:\.(\d+))?)?$")
VTT_TIMES = re.compile(
    r"(\d{2}:\d{2}:\d{2}\.\d{3})\s*-->\s*(\d{2}:\d{2}:\d{2}\.\d{3})"
)
TIME_KEY = re.compile(
    r"^(logged|timestamp|time|ts|at|when|datetime|created|event_time)$", re.I
)


@dataclass
class Row:
    file: str
    row: int
    raw: str
    source: str
    device: Optional[str] = None
    local: Optional[datetime] = None
    utc: Optional[datetime] = None
    precision: str = "sec"  # sec | min | rel
    rel_seconds: Optional[float] = None
    fields: dict = field(default_factory=dict)
    text: str = ""
    signatures: set = field(default_factory=set)

    @property
    def blob(self) -> str:
        return " ".join(x for x in (self.text, self.raw) if x)


def read_bytes_text(path: Path) -> str:
    data = path.read_bytes()
    if data.startswith(b"\xff\xfe") or data.startswith(b"\xfe\xff"):
        return data.decode("utf-16")
    for enc in ("utf-8-sig", "cp1252"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1", errors="replace")


def parse_vtt_clock(value: str) -> float:
    h, m, rest = value.split(":")
    s, _, frac = rest.partition(".")
    return int(h) * 3600 + int(m) * 60 + int(s) + int(frac or "0") / 1000.0


def parse_timestamp(value: Any) -> tuple[Optional[datetime], Optional[datetime], str]:
    """Return (local_naive, utc_aware, precision)."""
    if value is None or value == "":
        return None, None, "sec"
    if isinstance(value, bool):
        return None, None, "sec"
    if isinstance(value, (int, float)):
        n = float(value)
        if n > 1e14:
            n = n / 1000.0
        if n > 1e11:
            n = n / 1000.0
        if n > 1e9:
            utc = datetime.fromtimestamp(n, tz=timezone.utc)
            return utc.replace(tzinfo=None), utc, "sec"
        return None, None, "sec"
    s = str(value).strip()
    if s.isdigit() or re.fullmatch(r"\d+\.0", s):
        return parse_timestamp(int(float(s)))
    m = TIME_ONLY.match(s)
    if m:
        prec = "min" if m.group(3) is None else "sec"
        micro = 0
        if m.group(4):
            micro = int((m.group(4) + "000000")[:6])
        local = datetime(1900, 1, 1, int(m.group(1)), int(m.group(2)), int(m.group(3) or 0), micro)
        return local, None, prec
    s_iso = s.replace("Z", "+00:00")
    if re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}(?:\.\d+)?", s):
        s_iso = s.replace(" ", "T")
    try:
        dt = datetime.fromisoformat(s_iso)
    except ValueError:
        return None, None, "sec"
    if dt.tzinfo is not None:
        utc = dt.astimezone(timezone.utc)
        local = dt.replace(tzinfo=None)
        return local, utc, "sec"
    return dt, None, "sec"


def _offset_from_rows(rows: list[Row]) -> Optional[timedelta]:
    offsets = []
    for r in rows:
        if r.utc is not None and r.local is not None:
            # local wall vs utc: offset = local - utc_naive
            offsets.append(r.local - r.utc.replace(tzinfo=None))
    if not offsets:
        return None
    # unique-ish offset
    secs = sorted(o.total_seconds() for o in offsets)
    mid = secs[len(secs) // 2]
    if all(abs(x - mid) <= 1 for x in secs):
        return timedelta(seconds=mid)
    return None


def _apply_local_offset(rows: list[Row], off: timedelta) -> None:
    for r in rows:
        if r.utc is None and r.local is not None and r.precision != "rel":
            if r.local.year == 1900:
                continue
            aware = (r.local - off).replace(tzinfo=timezone.utc)
            r.utc = aware


def fill_naive_with_file_offset(rows: list[Row]) -> None:
    off = _offset_from_rows(rows)
    if off is None:
        return
    _apply_local_offset(rows, off)


def attach_date(rows: list[Row], default_date: Optional[datetime]) -> None:
    if default_date is None:
        return
    d = default_date.date()
    for r in rows:
        if r.local is not None and r.local.year == 1900:
            r.local = r.local.replace(year=d.year, month=d.month, day=d.day)
            if r.precision == "min":
                r.local = r.local.replace(second=30)


def load_records_dir(records_dir: Path, default_date: Optional[datetime] = None) -> list[Row]:
    rows: list[Row] = []
    if not records_dir.is_dir():
        return rows
    for path in sorted(records_dir.iterdir()):
        if not path.is_file():
            continue
        name = path.name
        lower = name.lower()
        try:
            text = read_bytes_text(path)
        except OSError:
            continue
        if lower.endswith(".vtt") or text.lstrip().startswith("WEBVTT"):
            parsed = parse_vtt(path, text)
        elif lower.endswith(".json"):
            parsed = parse_json_records(path, text)
        elif lower.endswith(".csv") or lower.endswith(".tsv"):
            parsed = parse_csv_records(path, text)
        else:
            parsed = []
        attach_date(parsed, default_date)
        fill_naive_with_file_offset(parsed)
        assign_signatures(parsed)
        rows.extend(parsed)
    return rows


def parse_csv_records(path: Path, text: str) -> list[Row]:
    lines = text.splitlines()
    data_lines = []
    header_idx = None
    for i, line in enumerate(lines):
        stripped = line.lstrip("\ufeff").strip()
        if not stripped:
            continue
        if stripped.startswith("#"):
            continue
        if header_idx is None:
            header_idx = i
            continue
        data_lines.append((i, line))
    if header_idx is None:
        return []
    dialect_src = "\n".join([lines[header_idx]] + [ln for _, ln in data_lines[:20]])
    try:
        dialect = csv.Sniffer().sniff(dialect_src, delimiters=",\t;|")
    except csv.Error:
        dialect = csv.excel
    reader = csv.DictReader(
        io.StringIO("\n".join([lines[header_idx]] + [ln for _, ln in data_lines])),
        dialect=dialect,
    )
    rows = []
    for rec, (i, raw_line) in zip(reader, data_lines):
        fields = { (k or "").strip(): (v.strip() if isinstance(v, str) else v) for k, v in rec.items() if k is not None }
        tval = None
        for key, val in fields.items():
            if TIME_KEY.match(key.strip()):
                tval = val
                break
        if tval is None:
            for val in fields.values():
                if val and ISO_TS.match(str(val).strip()):
                    tval = val
                    break
                if str(val).strip().isdigit() and len(str(val).strip()) >= 10:
                    tval = val
                    break
        local, utc, prec = parse_timestamp(tval)
        device = None
        for k, v in fields.items():
            if k.lower() in ("device", "cam", "camera", "unit", "source"):
                device = str(v)
                break
        text_bits = [str(v) for v in fields.values() if v]
        rows.append(
            Row(
                file=path.name,
                row=i + 1,
                raw=raw_line,
                source="csv",
                device=device,
                local=local,
                utc=utc,
                precision=prec,
                fields=fields,
                text=" ".join(text_bits),
            )
        )
    return rows


def _balanced_object(raw: str, needle: str) -> Optional[str]:
    idx = raw.find(needle)
    if idx < 0:
        return None
    start = raw.rfind("{", 0, idx + 1)
    if start < 0:
        return None
    depth = 0
    in_str = False
    esc = False
    for j in range(start, len(raw)):
        ch = raw[j]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return raw[start : j + 1]
    return None


def _walk_event_lists(obj: Any) -> Iterable[list]:
    if isinstance(obj, list) and obj and all(isinstance(x, dict) for x in obj):
        keys = set()
        for x in obj[:8]:
            keys.update(str(k).lower() for k in x.keys())
        if keys & {"logged", "timestamp", "time", "ts", "type", "event", "id", "at"}:
            yield obj
    if isinstance(obj, dict):
        for v in obj.values():
            yield from _walk_event_lists(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _walk_event_lists(v)


def parse_json_records(path: Path, text: str) -> list[Row]:
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return []
    events = None
    for lst in _walk_event_lists(data):
        events = lst
        break
    if events is None:
        return []
    rows = []
    used_needles = set()
    for n, ev in enumerate(events, start=1):
        if not isinstance(ev, dict):
            continue
        tval = None
        for k, v in ev.items():
            if TIME_KEY.match(str(k)):
                tval = v
                break
        local, utc, prec = parse_timestamp(tval)
        needle = None
        for k in ("id", "event_id", "uuid"):
            if k in ev and ev[k] not in (None, ""):
                candidate = json.dumps(ev[k])
                if text.find(candidate) >= 0 and candidate not in used_needles:
                    needle = candidate
                    used_needles.add(candidate)
                    break
        if needle is None:
            dumped = json.dumps(ev, ensure_ascii=False)
            # Prefer a unique string field present in the file
            for v in ev.values():
                if isinstance(v, str) and len(v) >= 4 and text.count(json.dumps(v)) == 1:
                    needle = json.dumps(v)
                    break
        raw = _balanced_object(text, needle) if needle else None
        if not raw:
            # last resort: a value that does exist in the file
            raw = next((str(v) for v in ev.values() if isinstance(v, str) and v in text), dumped)
        device = None
        for k in ("unit", "device", "camera"):
            if k in ev:
                device = str(ev[k])
                break
        rows.append(
            Row(
                file=path.name,
                row=n,
                raw=raw,
                source="json",
                device=device,
                local=local,
                utc=utc,
                precision=prec,
                fields={str(k): v for k, v in ev.items()},
                text=json.dumps(ev, ensure_ascii=False),
            )
        )
    fill_naive_with_file_offset(rows)
    return rows


def parse_vtt(path: Path, text: str) -> list[Row]:
    lines = text.splitlines()
    i = 0
    if lines and lines[0].lstrip("\ufeff").startswith("WEBVTT"):
        i = 1
    cues: list[Row] = []
    cue_no = 0
    while i < len(lines):
        line = lines[i].strip()
        if not line or line.startswith("NOTE") or line.startswith("STYLE") or line.startswith("REGION"):
            i += 1
            continue
        ident = None
        if VTT_TIMES.search(line) is None and i + 1 < len(lines) and VTT_TIMES.search(lines[i + 1]):
            ident = line
            i += 1
            line = lines[i].strip()
        m = VTT_TIMES.search(line)
        if not m:
            i += 1
            continue
        start_rel = parse_vtt_clock(m.group(1))
        i += 1
        text_lines = []
        block_start = i - 1
        while i < len(lines) and lines[i].strip():
            text_lines.append(lines[i])
            i += 1
        cue_no += 1
        payload = "\n".join(text_lines)
        raw = "\n".join(lines[block_start:i])
        fields = {"start": m.group(1), "end": m.group(2), "id": ident or str(cue_no)}
        cues.append(
            Row(
                file=path.name,
                row=cue_no,
                raw=raw,
                source="vtt",
                device=ident,
                local=None,
                utc=None,
                precision="rel",
                rel_seconds=start_rel,
                fields=fields,
                text=payload,
            )
        )
        i += 1
    return cues


SIG_RULES = [
    ("911", re.compile(r"\b911\b|911_call", re.I)),
    ("on_scene", re.compile(r"on[_\s-]?scene", re.I)),
    ("dispatched", re.compile(r"unit_dispatched|\bdispatched\b", re.I)),
    ("stop_lot", re.compile(r"\b(lot|stopped|stopping|pulling in|pulled in)\b", re.I)),
]


def assign_signatures(rows: list[Row]) -> None:
    for r in rows:
        blob = r.blob
        typ = str(r.fields.get("type") or r.fields.get("event") or "")
        author = str(r.fields.get("Author") or r.fields.get("author") or "")
        for name, pat in SIG_RULES:
            if pat.search(blob) or pat.search(typ):
                r.signatures.add(name)
        if "911" not in r.signatures and re.search(r"\bcaller\b", blob, re.I):
            if re.search(r"dispatch", author, re.I) or r.source == "json":
                r.signatures.add("911")
        speed = _num_field(r, ("speed_mph", "speed", "mph"))
        zone = _num_field(r, ("zone_mph", "zone", "posted", "limit"))
        if speed is not None:
            r.signatures.add(f"speed_{int(speed)}")
            if zone is not None:
                r.signatures.add(f"speed_{int(speed)}_zone_{int(zone)}")


def _num_field(r: Row, names: tuple[str, ...]) -> Optional[float]:
    lower = {k.lower(): v for k, v in r.fields.items()}
    for n in names:
        if n.lower() in lower:
            try:
                return float(str(lower[n.lower()]).replace(",", ""))
            except ValueError:
                return None
    return None
