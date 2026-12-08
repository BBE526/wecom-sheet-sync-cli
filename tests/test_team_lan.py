from http.client import HTTPConnection
from http.server import HTTPServer
import json
from pathlib import Path
import secrets
from socketserver import TCPServer
from tempfile import TemporaryDirectory
import threading
import time
import unittest
from unittest.mock import patch

from test_customer_creation import POLICY, TEMPLATE
from test_team_portal import PortalTransport
from wecom_sheet_sync.manual_store import ManualStore
from wecom_sheet_sync.team_lan import make_lan_server


class WifiPortalTests(unittest.TestCase):
    host = "192.168.171.9"
    interface = host + "/24"

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db = Path(temp.name) / "workspace.sqlite3"
        self.admin = ManualStore(self.db)
        self.set_target("first")
        template = dict(TEMPLATE, url="https://doc.weixin.qq.com/smartsheet/sourceFile?tab=sourceTab")
        self.admin.set_customer_template(template, POLICY["seeds"])
        self.transport = PortalTransport()
        self.code = secrets.token_urlsafe(18)

        # Simulate the Wi-Fi interface using a real socket bound exclusively to
        # loopback. The request handler still receives a distinct client IP.
        original_bind = HTTPServer.server_bind
        original_accept = TCPServer.get_request
        self.peer = "192.168.171.70"

        def bind_on_loopback(server):
            self.assertEqual(server.server_address[0], self.host)
            server.server_address = ("127.0.0.1", server.server_address[1])
            original_bind(server)
            server.server_address = (self.host, server.server_port)

        def accept_wifi_peer(server):
            connection, addr = original_accept(server)
            return connection, (self.peer, addr[1])

        self.enterContext(patch.object(HTTPServer, "server_bind", bind_on_loopback))
        self.enterContext(patch.object(TCPServer, "get_request", accept_wifi_peer))
        self.server = self.serve()

    def set_target(self, name):
        self.admin.add_target({"docid": name, "name": name, "sheet_id": "tab", "sheet_title": "反馈"})

    def serve(self, port=0):
        server = make_lan_server(self.db, port, interface=self.interface, access_code=self.code,
                                 transport_factory=lambda: self.transport)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        return server

    def request(self, method, path, body=None, *, cookie=None, headers=None, server=None):
        server = server or self.server
        authority = f"{self.host}:{server.server_port}"
        fields = {"Host": authority}
        if body is not None:
            fields.update({"Origin": "http://" + authority, "Content-Type": "application/json"})
        if cookie:
            fields["Cookie"] = cookie
        fields.update(headers or {})
        conn = HTTPConnection("127.0.0.1", server.server_port, timeout=3)
        try:
            conn.request(method, path, body=json.dumps(body) if body is not None else None, headers=fields)
            response = conn.getresponse()
            raw = response.read().decode("utf-8")
            payload = json.loads(raw) if response.headers.get_content_type() == "application/json" else raw
            return response.status, payload, response.getheader("Set-Cookie")
        finally:
            conn.close()

    def login(self):
        status, data, cookie = self.request("POST", "/api/team/login", {"code": self.code})
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertIn("httponly", cookie.lower())
        self.assertIn("samesite=strict", cookie.lower())
        self.assertNotIn(self.code, cookie)
        return cookie.split(";", 1)[0]

    def test_login_required_then_only_creation_permissions(self):
        status, html, _ = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("访问码", html)
        self.assertNotIn(self.code, html)
        self.assertEqual(self.request("GET", "/api/team/session")[0], 403)
        self.assertEqual(self.request("POST", "/api/team/create", {"title": "客户甲"})[0], 403)
        status, _, cookie = self.request("POST", "/api/team/login", {"code": "wrong"})
        self.assertEqual((status, cookie), (403, None))
        cookie = self.login()
        status, session, _ = self.request("GET", "/api/team/session", cookie=cookie)
        self.assertEqual(status, 200)
        self.assertEqual(session, {"can_create": True, "can_view": False, "template_ready": True})
        for method, path, body in (("GET", "/api/team/tables", None), ("POST", "/api/team/pending", {"client_id": 1}),
                                   ("GET", "/api/state", None), ("POST", "/api/jobs", {"kind": "sync"})):
            with self.subTest(path=path):
                self.assertIn(self.request(method, path, body, cookie=cookie)[0], (403, 404))
        self.assertEqual(self.admin.jobs(), [])

    def test_two_browsers_can_only_get_their_own_results_on_launch_target(self):
        first = self.login()
        other = self.login()
        self.assertNotEqual(first, other)
        self.set_target("second")
        status, data, _ = self.request("POST", "/api/team/create", {"title": "客户甲"}, cookie=first)
        self.assertEqual(status, 202)
        path = "/api/team/requests/" + data["request_id"]
        self.assertEqual(self.request("GET", path, cookie=other)[0], 404)
        deadline = time.monotonic() + 8
        while True:
            status, result, _ = self.request("GET", path, cookie=first)
            self.assertEqual(status, 200)
            if result["status"] not in ("queued", "running"):
                break
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.02)
        self.assertEqual(result["status"], "done")
        self.assertEqual(result["url"], "https://doc.weixin.qq.com/smartsheet/createdFile?tab=targetTab")
        self.assertEqual(self.transport.creates, 1)
        self.assertEqual(self.admin.clients(), [])
        client, = ManualStore(self.db, target_id="first").clients()
        self.assertEqual(client["name"], "客户甲")

    def test_subnet_origin_and_host_are_checked_for_authenticated_browsers(self):
        cookie = self.login()
        body = {"title": "客户甲"}
        for changed in ({"Origin": "null"}, {"Origin": "http://example.org"}, {"Host": "localhost"},
                        {"X-Forwarded-For": self.peer}):
            with self.subTest(headers=changed):
                status, _, _ = self.request("POST", "/api/team/create", body, cookie=cookie, headers=changed)
                self.assertEqual(status, 403)
        self.peer = "192.168.172.10"
        self.assertEqual(self.request("GET", "/api/team/session", cookie=cookie)[0], 403)
        self.assertEqual(self.request("POST", "/api/team/login", {"code": self.code})[0], 403)
        self.assertEqual(self.admin.jobs(), [])

    def test_restarted_portal_expires_previous_code_and_browser_sessions(self):
        cookie = self.login()
        old_code = self.code
        self.code = secrets.token_urlsafe(18)
        self.server.shutdown()
        self.server.server_close()
        restarted = self.serve(self.server.server_port)
        self.assertEqual(self.request("GET", "/api/team/session", cookie=cookie, server=restarted)[0], 403)
        status, _, new_cookie = self.request("POST", "/api/team/login", {"code": old_code}, server=restarted)
        self.assertEqual((status, new_cookie), (403, None))

    def test_rejects_unspecified_loopback_and_public_interfaces(self):
        for interface in ("0.0.0.0/0", "127.0.0.1/8", "203.0.113.10/24", "192.168.171.9/0"):
            with self.subTest(interface=interface), self.assertRaises(ValueError):
                make_lan_server(self.db, 0, interface=interface, access_code=self.code)
