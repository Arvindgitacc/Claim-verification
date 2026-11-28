import json
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib import request
from urllib.error import HTTPError

ROOT = Path(__file__).resolve().parents[1]
import sys
sys.path.insert(0, str(ROOT))

from plearun.webserver import Handler, parse_multipart, save_uploads


class Multipart(unittest.TestCase):
    def test_parse_report_and_records(self):
        boundary = "----PlearunTest"
        body = (
            f"--{boundary}\r\n"
            'Content-Disposition: form-data; name="report"; filename="r.txt"\r\n'
            "Content-Type: text/plain\r\n\r\n"
            "A 911 call reporting the incident was logged at 21:11.\r\n"
            f"--{boundary}\r\n"
            'Content-Disposition: form-data; name="records"; filename="n.csv"\r\n'
            "Content-Type: text/csv\r\n\r\n"
            "ID,Author,Note,Time\nN-1,Dispatch,Caller described vehicle weaving,21:11\n"
            f"--{boundary}--\r\n"
        ).encode("utf-8")
        headers = {"Content-Type": f"multipart/form-data; boundary={boundary}"}
        form = parse_multipart(headers, body)
        self.assertIn("report", form)
        self.assertEqual(form["report"][0][0], "r.txt")
        self.assertIn(b"911", form["report"][0][1])
        self.assertEqual(form["records"][0][0], "n.csv")

    def test_save_uploads_strips_paths(self):
        report, rec = save_uploads("../evil.txt", b"hi", [("..\\x.csv", b"a,b\n")])
        self.assertEqual(report.name, "evil.txt")
        self.assertEqual(next(rec.iterdir()).name, "x.csv")


class Server(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f"http://127.0.0.1:{cls.port}"

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def test_home_and_health(self):
        with request.urlopen(self.base + "/api/health") as res:
            self.assertEqual(json.loads(res.read())["ok"], True)
        with request.urlopen(self.base + "/") as res:
            html = res.read().decode("utf-8")
            self.assertIn("Incident claim checker", html)

    def test_run_sample(self):
        req = request.Request(self.base + "/api/run-sample", data=b"", method="POST")
        with request.urlopen(req) as res:
            data = json.loads(res.read())
        self.assertGreaterEqual(len(data["findings"]), 4)
        self.assertIn(data["findings"][0]["finding"], {"match", "conflict", "not_settled", "not_checkable"})

    def test_missing_report_rejected(self):
        boundary = "----Empty"
        body = f"--{boundary}--\r\n".encode()
        req = request.Request(
            self.base + "/api/run",
            data=body,
            method="POST",
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        )
        with self.assertRaises(HTTPError) as ctx:
            request.urlopen(req)
        self.assertEqual(ctx.exception.code, 400)


if __name__ == "__main__":
    unittest.main()
