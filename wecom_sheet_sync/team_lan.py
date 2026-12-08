"""Create-only access for coworkers on the same Wi-Fi subnet."""
from __future__ import annotations

import hmac
from http.server import ThreadingHTTPServer
from ipaddress import IPv4Address, IPv4Interface, IPv4Network
import re
import secrets

from .manual import ROOT
from .team_portal import ASSETS, UNAVAILABLE_TEMPLATE, team_handler, team_workspace


PRIVATE_NETWORKS = tuple(IPv4Network(cidr) for cidr in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
LOGIN_ASSETS = {
    "/lan-login.js": ("lan-login.js", "text/javascript"),
    "/team.css": ASSETS["/team.css"],
    "/manual.css": ASSETS["/manual.css"],
}


def parse_lan_interface(value):
    if isinstance(value, str) and "/" not in value:
        raise ValueError("请提供 Wi-Fi 的 IPv4 地址及其子网前缀。")
    try:
        interface = IPv4Interface(value)
    except (ValueError, TypeError):
        raise ValueError("Wi-Fi 的 IPv4 地址或子网前缀无效。") from None
    net = interface.network
    if not any(net.subnet_of(block) for block in PRIVATE_NETWORKS):
        raise ValueError("请选择使用私有 IPv4 子网的 Wi-Fi 网卡。")
    if net.prefixlen == 32 or (net.prefixlen < 31 and interface.ip in (net.network_address, net.broadcast_address)):
        raise ValueError("请选择能连接同网段设备的 Wi-Fi 主机地址。")
    return interface


def make_lan_server(db_path, port, *, interface, access_code, target_id=None, transport_factory=None):
    interface = parse_lan_interface(interface)
    if not isinstance(access_code, str) or not re.fullmatch(r"[A-Za-z0-9_-]{16,128}", access_code):
        raise ValueError("请使用启动器生成的随机访问码。")
    if type(port) is not int or not 0 <= port <= 65535:
        raise ValueError("局域网端口应在 0 至 65535 之间。")
    app, target = team_workspace(db_path, target_id, transport_factory)
    if not app.template_ready():
        raise ValueError(UNAVAILABLE_TEMPLATE)
    session_key = secrets.token_bytes(32)

    def signed_session(browser_id):
        signature = hmac.digest(session_key, browser_id.encode("ascii"), "sha256").hex()
        return f"{browser_id}.{signature}"

    def browser_session(request):
        name = f"wecom_lan_{request.server.server_port}="
        matches = [item.strip()[len(name):] for header in request.headers.get_all("Cookie", [])
                   for item in header.split(";") if item.strip().startswith(name)]
        if len(matches) != 1 or not re.fullmatch(r"[0-9a-f]{32}\.[0-9a-f]{64}", matches[0]):
            return None
        browser_id = matches[0].split(".")[0]
        return browser_id if hmac.compare_digest(matches[0], signed_session(browser_id)) else None

    def identify(request):
        browser_id = browser_session(request)
        return (browser_id, True, False) if browser_id else None

    class LanHandler(team_handler(app, target, identify)):
        timeout = 20

        def log_request(self, code="-", size="-"):
            # Receipt tokens are part of request paths. Omit URLs from local logs.
            self.log_message("%s %s", self.command, code)

        def direct_request(self):
            host = str(interface.ip)
            if self.server.server_port != 80:
                host += f":{self.server.server_port}"
            hosts = self.headers.get_all("Host", [])
            origins = self.headers.get_all("Origin", [])
            own_origin = ["http://" + host]
            if (IPv4Address(self.client_address[0]) in interface.network and
                    self.path.startswith("/") and hosts == [host] and
                    (origins == own_origin or (self.command == "GET" and not origins)) and
                    not any(h.lower() == "forwarded" or h.lower().startswith(("x-forwarded-", "tailscale-"))
                            for h in self.headers)):
                return True
            self.reply(403, {"error": "请在同一 Wi-Fi 子网内，直接打开启动器显示的地址。"})
            return False

        def do_GET(self):
            if not self.direct_request():
                return
            path = self.path.partition("?")[0]
            asset = LOGIN_ASSETS.get(path)
            if path == "/" and not browser_session(self):
                asset = ("lan-login.html", "text/html")
            if asset:
                filename, mime = asset
                return self.reply(200, (ROOT / "ui" / filename).read_bytes(), mime)
            return super().do_GET()

        def do_POST(self):
            if not self.direct_request():
                return
            if self.path != "/api/team/login":
                return super().do_POST()
            body = self.read_fields({"code"})
            if body is None:
                return
            submitted = body["code"]
            if not isinstance(submitted, str) or not submitted.isascii() or not hmac.compare_digest(submitted, access_code):
                return self.reply(403, {"error": "访问码不正确，请核对启动窗口里的当前访问码。"})
            browser_id = browser_session(self) or secrets.token_hex(16)
            cookie = f"wecom_lan_{self.server.server_port}={signed_session(browser_id)}; Path=/; HttpOnly; SameSite=Strict"
            return self.reply(200, {"ok": True}, headers=[("Set-Cookie", cookie)])

    server = ThreadingHTTPServer((str(interface.ip), port), LanHandler)
    server.target = target
    return server
