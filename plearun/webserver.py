"""Localhost-only UI for the claim checker. No extra packages."""
from __future__ import annotations

import json
import mimetypes
import posixpath
import re
import tempfile
import threading
import webbrowser
from email import message_from_bytes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from .pipeline import run

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
SAMPLE_REPORT = ROOT / "reports" / "report_fictional_02.txt"
SAMPLE_RECORDS = ROOT / "records"
MAX_UPLOAD = 25 * 1024 * 1024
SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")


def pack_root() -> Path:
    return ROOT


def run_checker(report: Path, records_dir: Path) -> dict:
    return run(report, records_dir)


def save_uploads(report_name: str, report_bytes: bytes, files: list[tuple[str, bytes]]) -> tuple[Path, Path]:
    tmp = Path(tempfile.mkdtemp(prefix="plearun_ui_"))
    rec_dir = tmp / "records"
    rec_dir.mkdir()
    rname = _safe_filename(report_name) or "report.txt"
    report_path = tmp / rname
    report_path.write_bytes(report_bytes)
    for name, data in files:
        fname = _safe_filename(name)
        if not fname:
            continue
        (rec_dir / fname).write_bytes(data)
    return report_path, rec_dir


def _safe_filename(name: str) -> str:
    base = Path(name.replace("\\", "/")).name
    cleaned = SAFE_NAME.sub("_", base).strip("._")
    return cleaned[:180]


def parse_multipart(headers: dict[str, str], body: bytes) -> dict[str, list[tuple[str, bytes]]]:
    header_blob = b""
    for k, v in headers.items():
        header_blob += f"{k}: {v}\r\n".encode("utf-8", errors="replace")
    header_blob += b"\r\n"
    msg = message_from_bytes(header_blob + body)
    out: dict[str, list[tuple[str, bytes]]] = {}
    if not msg.is_multipart():
        return out
    for part in msg.walk():
        if part.get_content_maintype() == "multipart":
            continue
        disp = part.get("Content-Disposition", "")
        name_m = re.search(r'name="([^"]+)"', disp)
        if not name_m:
            continue
        field = name_m.group(1)
        fn_m = re.search(r'filename="([^"]*)"', disp)
        filename = fn_m.group(1) if fn_m else ""
        payload = part.get_payload(decode=True)
        if payload is None:
            raw = part.get_payload()
            payload = raw.encode("utf-8") if isinstance(raw, str) else b""
        out.setdefault(field, []).append((filename, payload))
    return out


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args) -> None:
        return

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        if path == "/api/health":
            return self._json(200, {"ok": True})
        if path in ("/", "/index.html"):
            return self._file(WEB / "index.html", "text/html; charset=utf-8")
        if path.startswith("/static/"):
            rel = posixpath.normpath(path[len("/static/") :]).lstrip("/")
            if not rel or rel.startswith(".."):
                return self._error(403, "forbidden")
            target = (WEB / rel).resolve()
            try:
                target.relative_to(WEB.resolve())
            except ValueError:
                return self._error(403, "forbidden")
            if not target.is_file():
                return self._error(404, "not found")
            ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
            return self._file(target, ctype)
        self._error(404, "not found")

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_UPLOAD * 4:
            return self._error(413, "upload too large")
        body = self.rfile.read(length) if length else b""
        if path == "/api/run-sample":
            try:
                result = run_checker(SAMPLE_REPORT, SAMPLE_RECORDS)
            except Exception as exc:
                return self._json(500, {"error": str(exc)})
            return self._json(200, result)
        if path == "/api/run":
            headers = {k: v for k, v in self.headers.items()}
            try:
                form = parse_multipart(headers, body)
            except Exception:
                return self._error(400, "could not parse upload")
            reports = form.get("report") or []
            records = form.get("records") or []
            if not reports or not reports[0][1]:
                return self._error(400, "report file is required")
            rec_files = [(n, b) for n, b in records if n and b]
            if not rec_files:
                return self._error(400, "at least one record file is required")
            for _, blob in rec_files + reports:
                if len(blob) > MAX_UPLOAD:
                    return self._error(413, "a file exceeds the 25 MB limit")
            try:
                report_path, rec_dir = save_uploads(reports[0][0], reports[0][1], rec_files)
                result = run_checker(report_path, rec_dir)
            except Exception as exc:
                return self._json(500, {"error": str(exc)})
            return self._json(200, result)
        self._error(404, "not found")

    def _file(self, path: Path, content_type: str) -> None:
        data = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _json(self, status: int, obj: dict) -> None:
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _error(self, status: int, message: str) -> None:
        self._json(status, {"error": message})


def serve(host: str = "127.0.0.1", port: int = 8765, open_browser: bool = True) -> None:
    httpd = ThreadingHTTPServer((host, port), Handler)
    url = f"http://{host}:{port}/"
    print(f"Plearun UI: {url}", flush=True)
    if open_browser:
        threading.Timer(0.4, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped", flush=True)
    finally:
        httpd.server_close()
