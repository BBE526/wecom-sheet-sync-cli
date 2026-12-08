from http.client import HTTPConnection
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import time
import unittest

from test_customer_creation import CreationTransport, POLICY, TEMPLATE
from wecom_sheet_sync.manual_store import ManualStore
from wecom_sheet_sync.team_portal import make_server


class PortalTransport(CreationTransport):
    def rows(self, ref, sheet_title=None, *, fields=None):
        return super().rows(ref, sheet_title)

    def inspect_document(self, docid):
        if docid == TEMPLATE["docid"]:
            return {"docid": docid, "title": TEMPLATE["name"], "sheets": [
                {"type": "smartsheet", "id": TEMPLATE["sheet_id"], "title": TEMPLATE["sheet_title"]}]}
        return super().inspect_document(docid)


class TeamPortalTests(unittest.TestCase):
    origin = "https://work.example.ts.net:8444"
    creator = "create@example.com"
    viewer = "view@example.com"
    both = "both@example.com"

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "work.sqlite3"
        self.admin = ManualStore(self.path)
        self.admin.add_target(self.ref("b1", "指定总表"))
        self.admin.register(self.ref("a1", "客户一"))
        self.template = dict(TEMPLATE, url="https://doc.weixin.qq.com/smartsheet/sourceFile?tab=sourceTab")
        self.admin.set_customer_template(self.template, POLICY["seeds"])
        self.transport = PortalTransport()
        self.server = self.serve(origin=self.origin, creators=[self.creator, self.both],
                                 viewers=[self.viewer, self.both])

    @staticmethod
    def ref(docid, name):
        return {"docid": docid, "name": name, "sheet_id": "tab", "sheet_title": "反馈",
                "url": f"https://doc.weixin.qq.com/smartsheet/{docid}?tab=tab"}

    def serve(self, **options):
        server = make_server(self.path, 0, transport_factory=lambda: self.transport, **options)
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server

    def request(self, login, method, path, body=None, *, server=None, headers=None):
        endpoint = server or self.server
        authority = self.origin.split("//")[1]
        fields = {"Host": authority, "Tailscale-User-Login": login, "X-Forwarded-Proto": "https"}
        if server:
            fields = {"Host": f"127.0.0.1:{server.server_port}"}
        if method == "POST":
            origin = ("http://" + fields["Host"]) if server else self.origin
            fields.update({"Origin": origin, "Content-Type": "application/json"})
        fields.update(headers or {})
        conn = HTTPConnection("127.0.0.1", endpoint.server_port, timeout=4)
        try:
            conn.request(method, path, body=json.dumps(body) if body is not None else None, headers=fields)
            response = conn.getresponse()
            return response.status, json.loads(response.read())
        finally:
            conn.close()

    def await_result(self, path):
        deadline = time.monotonic() + 4
        while True:
            status, outcome = self.request(self.creator, "GET", path)
            self.assertEqual(status, 200)
            if outcome["status"] not in ("queued", "running"):
                return outcome
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.01)

    def test_independent_grants_and_absence_of_admin_routes(self):
        for login, create, view in ((self.creator, True, False), (self.viewer, False, True), (self.both, True, True)):
            with self.subTest(login=login):
                status, session = self.request(login, "GET", "/api/team/session")
                self.assertEqual(status, 200)
                self.assertEqual((session["can_create"], session["can_view"]), (create, view))
                self.assertEqual("template_ready" in session, create)
                self.assertEqual(self.request(login, "GET", "/api/state")[0], 404)
                self.assertEqual(self.request(login, "POST", "/api/jobs", {"kind": "sync"})[0], 404)
        self.assertEqual(self.request("unknown@example.com", "GET", "/api/team/session")[0], 403)
        self.assertEqual(self.request(self.creator, "GET", "/api/team/tables")[0], 403)
        self.assertEqual(self.request(self.creator, "POST", "/api/team/pending", {"client_id": 1})[0], 403)
        self.assertEqual(self.request(self.viewer, "POST", "/api/team/create", {"title": "客户甲"})[0], 403)
        self.assertEqual(self.admin.jobs(), [])

    def test_creation_stays_with_pinned_b_and_only_requester_gets_new_url(self):
        self.admin.add_target(self.ref("b2", "另外一张总表"))
        self.admin.register(self.ref("a2", "另一家客户"))
        status, tables = self.request(self.viewer, "GET", "/api/team/tables")
        self.assertEqual(status, 200)
        self.assertEqual(tables["target"], {"id": "b1", "title": "指定总表"})
        self.assertEqual([c["title"] for c in tables["clients"]], ["客户一"])
        self.assertEqual(self.request(self.viewer, "POST", "/api/team/pending", {"client_id": 2})[0], 404)
        for extra in ({"target_id": "b2"}, {"template_client_id": 2}, {"kind": "sync"}):
            self.assertEqual(self.request(self.creator, "POST", "/api/team/create", {"title": "客户甲", **extra})[0], 400)
        status, submitted = self.request(self.creator, "POST", "/api/team/create", {"title": "客户甲"})
        self.assertEqual((status, set(submitted)), (202, {"request_id"}))
        path = "/api/team/requests/" + submitted["request_id"]
        self.assertEqual(self.request(self.both, "GET", path)[0], 404)
        self.assertEqual(self.request(self.viewer, "GET", path)[0], 404)
        outcome = self.await_result(path)
        self.assertEqual(outcome, {"status": "done", "url": "https://doc.weixin.qq.com/smartsheet/createdFile?tab=targetTab"})
        self.assertEqual(self.transport.adds, 2)
        self.assertEqual(self.admin.setting("target")["docid"], "b2")
        self.assertEqual([c["name"] for c in self.admin.clients()], ["另一家客户"])
        scoped = ManualStore(self.path, target_id="b1")
        self.assertEqual(scoped.clients()[-1]["name"], "客户甲")
        self.assertEqual(scoped.excluded_sources(scoped.clients()[-1], {}), {"1", "2"})
        status, counts = self.request(self.viewer, "POST", "/api/team/pending", {"client_id": scoped.clients()[-1]["id"]})
        self.assertEqual((status, counts["buckets"]), (200, []))

    def test_an_existing_unfinished_document_cannot_be_claimed_by_matching_title(self):
        self.admin.save_customer_creation("客户甲", {"docid": "private-existing-document"})
        status, submitted = self.request(self.creator, "POST", "/api/team/create", {"title": "客户甲"})
        self.assertEqual(status, 202)
        result = self.await_result("/api/team/requests/" + submitted["request_id"])
        self.assertEqual(result["status"], "failed")
        self.assertEqual(set(result), {"status", "message"})
        self.assertNotIn("private-existing-document", result["message"])
        self.assertEqual(self.admin.customer_creation("客户甲"), {"docid": "private-existing-document"})
        self.assertEqual(self.transport.creates, 0)

    def test_template_change_requires_restart_and_incomplete_config_is_readable(self):
        self.admin.set_customer_template(self.ref("replacement", "替换模板"), POLICY["seeds"])
        self.assertFalse(self.request(self.creator, "GET", "/api/team/session")[1]["template_ready"])
        self.assertEqual(self.request(self.creator, "POST", "/api/team/create", {"title": "客户甲"})[0], 409)
        self.assertEqual(self.transport.creates, 0)
        self.assertEqual(self.request(self.viewer, "GET", "/api/team/tables")[0], 200)

    def test_production_requires_authenticated_proxy_and_preview_is_direct_loopback_only(self):
        for changed in ({"Host": "localhost:8891"}, {"X-Forwarded-Proto": "http"}, {"Origin": "null"},
                        {"Tailscale-Funnel-Request": "1"}):
            self.assertEqual(self.request(self.creator, "GET", "/api/team/session", headers=changed)[0], 403)
        preview = self.serve(preview_role="viewer")
        self.assertEqual(self.request("", "GET", "/api/team/session", server=preview), (200, {"can_create": False, "can_view": True}))
        for changed in ({"X-Forwarded-For": "127.0.0.1"}, {"Tailscale-User-Login": self.creator},
                        {"Forwarded": "for=127.0.0.1"}, {"Host": "work.example.ts.net"}):
            self.assertEqual(self.request("", "GET", "/api/team/session", server=preview, headers=changed)[0], 403)
        self.assertEqual(self.request("", "POST", "/api/team/pending", {"client_id": 1}, server=preview,
                                      headers={"Origin": "http://unrelated.example"})[0], 403)

    def test_reject_missing_ambiguous_or_invalid_configuration(self):
        for config in ({}, {"origin": self.origin}, {"creators": [self.creator]},
                       {"preview_role": "both", "creators": [self.creator]}, {"preview_role": "admin"},
                       {"origin": self.origin, "creators": ["*@example.com"]},
                       {"preview_role": "viewer", "target_id": "unregistered-b"}):
            with self.subTest(config=config), self.assertRaises(ValueError):
                make_server(self.path, 0, **config)
