"""家の LAN で ESP32 を探し、見つけた場所を覚える。

ESP32 の IP アドレスは、ルーターの割り当てや、Wi-Fi と有線 LAN の切り替えで変わることがある。
同じ機器かどうかは MAC アドレスで見分ける。
"""

from __future__ import annotations

import http.client
import ipaddress
import json
import logging
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

log = logging.getLogger(__name__)


def device_id(mac: str) -> str:
    """MAC アドレスから機器を見分ける文字列を作る。

    ESP32 の有線 LAN の MAC アドレスは、Wi-Fi のものの先頭に「ローカル」の印（0x02）を付けた値になる。
    印を外して比べれば、Wi-Fi でも有線でも同じ機器と分かる。
    """
    try:
        parts = [int(x, 16) for x in mac.split(":")]
    except ValueError:
        return ""
    if len(parts) != 6 or not all(0 <= p <= 255 for p in parts) or not any(parts):
        return ""
    return ":".join(f"{p:02x}" for p in [parts[0] & ~0x02, *parts[1:]])


def probe(host: str, port: int = 80, timeout: float = 1.0) -> dict | None:
    """その IP アドレスが cat-toy の ESP32 なら状態を返す。"""
    try:
        with urllib.request.urlopen(f"http://{host}:{port}/status", timeout=timeout) as r:
            st = json.loads(r.read(4096).decode())
    except (OSError, http.client.HTTPException, ValueError):
        return None
    if isinstance(st, dict) and "fw" in st and "cmd_count" in st and device_id(str(st.get("mac", ""))):
        return {**st, "host": host}
    return None


def scan(near: str, port: int = 80, timeout: float = 1.0, workers: int = 64) -> list[dict]:
    """near と同じネットワーク（最後の数字だけが違う 254 個）を調べる。"""
    try:
        net = ipaddress.ip_network(f"{ipaddress.IPv4Address(near)}/24", strict=False)
    except ValueError as e:
        raise ValueError(f"ESP32 の場所が IP アドレスで書かれていないので、探せません: {near}") from e
    with ThreadPoolExecutor(workers) as ex:
        return [st for st in ex.map(lambda ip: probe(str(ip), port, timeout), net.hosts()) if st]


class HostBook:
    """見つけた ESP32 の場所を保存する（アプリを作り直しても覚えている）。

    設定（YAML など）に書かれた IP アドレスが前と同じ間だけ、覚えた場所を優先する。設定を書き換えたら、そちらに従う。
    """

    def __init__(self, path: Path, configured: str):
        self.path = path
        self.configured = configured
        self.host = configured
        self.device = ""
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            self.device = device_id(str(data.get("mac", "")))
            if data.get("configured") == configured and data.get("host"):
                self.host = str(ipaddress.IPv4Address(data["host"]))
        except FileNotFoundError:
            pass
        except (OSError, ValueError, AttributeError) as e:
            log.warning("%s を読めません（設定の IP アドレスを使います）: %s", path, e)

    def remember(self, host: str, mac: str) -> None:
        dev = device_id(mac)
        if not dev or (host == self.host and dev == self.device):
            return
        self.host, self.device = host, dev
        data = {"configured": self.configured, "host": host, "mac": dev}
        try:
            self.path.write_text(json.dumps(data, indent=1), encoding="utf-8")
        except OSError as e:
            log.warning("%s に保存できません: %s", self.path, e)
