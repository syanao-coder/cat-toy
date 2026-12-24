"""LAN の中の ESP32 探し（cattoy/discover.py）。"""

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from cattoy import discover


def test_device_id_ignores_wired_or_wireless():
    assert discover.device_id("98:C3:77:00:00:01") == discover.device_id("9a:c3:77:00:00:01")
    assert discover.device_id("98:C3:77:00:00:01") != discover.device_id("98:C3:77:00:00:02")
    for bad in ("", "00:00:00:00:00:00", "98:C3:77", "xx:C3:77:00:00:01", "1ff:C3:77:00:00:01"):
        assert discover.device_id(bad) == ""


@pytest.fixture
def server():
    box = {"body": b"{}"}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", str(len(box["body"])))
            self.end_headers()
            self.wfile.write(box["body"])

    srv = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield box, srv.server_address[1]
    srv.shutdown()


@pytest.mark.parametrize("body", [b"<html>printer</html>", b"[1]", b'{"fw": "1.0", "mac": "AA:BB:CC:00:00:01"}', b'{"fw": "x", "cmd_count": 1}'])
def test_probe_ignores_other_devices(server, body):
    box, port = server
    box["body"] = body
    assert discover.probe("127.0.0.1", port) is None


def test_scan_finds_only_cattoy(server, monkeypatch):
    box, port = server
    box["body"] = json.dumps({"fw": "0.5.0", "cmd_count": 0, "mac": "98:C3:77:00:00:01"}).encode()
    monkeypatch.setattr(discover.ipaddress.IPv4Network, "hosts", lambda self: iter(["127.0.0.1"]))  # 実際の LAN は調べない
    (found,) = discover.scan("127.0.0.7", port)
    assert found["host"] == "127.0.0.1" and found["fw"] == "0.5.0"
    with pytest.raises(ValueError, match="IP アドレス"):
        discover.scan("cattoy.local", port)


def test_host_book_survives_broken_file(tmp_path):
    path = tmp_path / "esp32.json"
    for text in ("{", "[]", '{"configured": "192.0.2.1", "host": "evil.example", "mac": "x"}'):
        path.write_text(text)
        assert discover.HostBook(path, "192.0.2.1").host == "192.0.2.1"
