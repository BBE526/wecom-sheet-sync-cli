import json
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
import tempfile
import threading
import unittest

from test_manual_console import ConsoleTransport
from wecom_sheet_sync.manual_app import ManualApp
from wecom_sheet_sync.manual_store import ManualStore
from wecom_sheet_sync.shared_admin import https_origin, shared_handler


class SharedAdminTests(unittest.TestCase):
    origin = "https://work.example.ts.net:8443"
    operator = "team@example.com"

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = ManualStore(Path(temp.name) / "workspace.sqlite3")
        self.app = ManualApp(self.store,ConsoleTransport)
        self.app.configure("a","b")
        endpoint = shared_handler(self.app,self.origin,[self.operator])
        self.server = ThreadingHTTPServer(("127.0.0.1",0),endpoint)
        threading.Thread(target=self.server.serve_forever,daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def request(self, method, path, *, replace=None, remove=(), duplicate=None):
        headers = {"Host":"work.example.ts.net:8443","Tailscale-User-Login":self.operator,
                   "X-Forwarded-Proto":"https"}
        payload = b""
        if method == "POST":
            payload = b'{"enabled":false,"target_id":"b"}'
            headers.update({"Content-Type":"application/json","Content-Length":str(len(payload)),"Origin":self.origin})
        headers.update(replace or {})
        for key in remove:
            del headers[key]
        conn = HTTPConnection("127.0.0.1",self.server.server_port,timeout=4)
        try:
            conn.putrequest(method,path,skip_host=True)
            for key,value in headers.items():
                conn.putheader(key,value)
            if duplicate:
                conn.putheader(*duplicate)
            conn.endheaders(payload)
            response = conn.getresponse()
            return response.status,response.read()
        finally:
            conn.close()

    def test_authenticated_operator_can_view_and_manage_the_workspace(self):
        self.assertEqual(self.request("GET","/")[0],200)
        code,data = self.request("GET","/api/health")
        self.assertEqual((code,json.loads(data)),(200,{"app":"wecom-shared-admin"}))
        self.assertEqual(json.loads(self.request("GET","/api/state")[1])["clients"][0]["id"],1)
        self.assertEqual(self.request("POST","/api/clients/1")[0],200)
        self.assertFalse(self.store.client(1)["enabled"])

    def test_failed_identity_host_or_origin_cannot_change_a_customer(self):
        cases = [
            {"remove":["Tailscale-User-Login"]}, {"replace":{"Tailscale-User-Login":"other@example.com"}},
            {"remove":["Origin"]}, {"replace":{"Origin":"https://other.example.ts.net:8443"}},
            {"replace":{"Host":"127.0.0.1:8890"}}, {"replace":{"X-Forwarded-Proto":"http"}},
            {"replace":{"Tailscale-Funnel-Request":"?1"}}, {"duplicate":("Tailscale-User-Login",self.operator)},
            {"duplicate":("Host","work.example.ts.net:8443")}, {"duplicate":("Origin",self.origin)},
        ]
        for fields in cases:
            with self.subTest(fields=fields):
                self.assertEqual(self.request("POST","/api/clients/1",**fields)[0],403)
        self.assertTrue(self.store.client(1)["enabled"])
        self.assertEqual(self.request("GET","/api/state",remove=["Tailscale-User-Login"])[0],403)

    def test_config_requires_https_serve_root_and_explicit_operators(self):
        self.assertEqual(https_origin("https://work.example.ts.net:443/"),"https://work.example.ts.net")
        for bad in ("http://work.example.ts.net","https://127.0.0.1:8890","https://work.example.ts.net/path",
                    "https://user@work.example.ts.net","https://work.example.ts.net:0"):
            with self.subTest(bad=bad),self.assertRaises(ValueError):
                https_origin(bad)
        for operators in ([],["*"],["*@example.com"]):
            with self.subTest(operators=operators),self.assertRaises(ValueError):
                shared_handler(self.app,self.origin,operators)
