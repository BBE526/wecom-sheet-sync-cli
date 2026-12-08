import json
from pathlib import Path
import tempfile
import unittest

from wecom_sheet_sync.manual_app import ManualApp, sheet_ref
from wecom_sheet_sync.manual_store import BusyError, ManualStore
from wecom_sheet_sync.manual_transport import CliError
from test_manual_engine import FakeTransport


class ConsoleTransport(FakeTransport):
    def __init__(self):
        super().__init__()
        self.names = {"a":"甲公司","b":"内部总表"}

    def inspect_document(self, url):
        key = url.split("/")[-1].split("?")[0]
        return {"docid":key,"title":self.names[key],"sheets":[{"id":"tab","title":"反馈","type":"smartsheet"}]}


class ConsoleTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = ManualStore(Path(tmp.name) / "manual.sqlite3")
        self.tr = ConsoleTransport()
        self.app = ManualApp(self.store, lambda:self.tr)
        self.app.configure("a","b")

    def job(self, kind, body=None):
        jid = self.app.start(kind,body or {},background=False)
        return next(j for j in self.store.jobs() if j["id"] == jid)

    def test_operator_matches_existing_row_then_updates_it(self):
        self.tr.data["a"]["a1"] = {"描述":"客户补充"}
        self.tr.data["b"]["historic"] = {"描述":"旧内容","企业名称":"甲公司","处理回复":"已有回复"}
        self.assertEqual(self.job("preview")["results"][0]["counts"]["review"],1)
        r = self.app.state()["reviews"][0]
        self.assertEqual(r["candidates"][0]["id"],"historic")
        self.assertEqual(self.job("resolve",dict(id=r["id"],action="bind",target_id="historic"))["status"],"done")
        self.assertFalse(self.tr.writes)
        self.assertEqual(self.job("sync")["results"][0]["counts"]["updated_b"],1)
        self.assertEqual(self.tr.data["a"]["a1"]["处理回复"],"已有回复")
        self.assertEqual(self.store.bindings(1),{"a1":"historic"})
        self.assertEqual(self.app.state()["reviews"],[])

    def test_stale_decision_cannot_bind_reassigned_company(self):
        self.tr.data["a"]["a1"] = {"描述":"客户"}
        self.tr.data["b"]["historic"] = {"描述":"旧内容","企业名称":"甲公司"}
        self.job("preview")
        r = self.store.reviews()[0]
        self.tr.data["b"]["historic"]["企业名称"] = "另一个客户"
        self.assertEqual(self.job("resolve",dict(id=r["id"],action="bind",target_id="historic"))["status"],"failed")
        self.assertFalse(self.store.bindings(1))
        self.assertFalse(self.tr.writes)

    def test_repurposed_candidate_invalidates_operator_selection(self):
        self.tr.data["a"]["a1"] = {"描述":"原工单"}
        self.tr.data["b"]["historic"] = {"描述":"原工单","企业名称":"甲公司"}
        self.job("preview")
        rid = self.store.reviews()[0]["id"]
        self.tr.data["b"]["historic"]["描述"] = "另一张工单"
        result = self.job("resolve",dict(id=rid,action="bind",target_id="historic"))
        self.assertEqual(result["status"],"failed")
        self.assertNotEqual(self.store.reviews()[0]["id"],rid)
        self.assertFalse(self.store.bindings(1))

    def test_independent_b_restoration_invalidates_new_row_approval(self):
        self.tr.data["a"]["a1"] = {"描述":"工单"}
        self.store.finish_add(1,"a1","missing")
        self.job("preview")
        rid = self.store.reviews()[0]["id"]
        self.assertEqual(self.job("resolve",dict(id=rid,action="create"))["status"],"done")
        self.tr.data["b"]["restored"] = {"描述":"工单","企业名称":"甲公司"}
        self.assertEqual(self.job("sync")["results"][0]["counts"]["review"],1)
        self.assertFalse(self.tr.writes)
        self.assertFalse(self.store.approved_sources(1))

    def test_no_unselected_or_paused_client_is_written(self):
        self.tr.data["a"]["a1"] = {"描述":"新反馈"}
        self.store.set_enabled(1,False)
        self.assertEqual(self.job("sync",{"client_ids":[1]})["status"],"failed")
        self.assertFalse(self.tr.writes)

    def test_restart_after_interrupted_add_blocks_retries(self):
        self.tr.data["a"]["a1"] = {"描述":"新反馈"}
        self.store.begin_add(1,"a1")
        self.app = ManualApp(ManualStore(self.store.path),lambda:self.tr)
        self.assertEqual(self.job("sync")["results"][0]["details"][0]["code"],"uncertain_add")
        self.assertFalse(self.tr.writes)

    def test_script_and_web_share_process_lock(self):
        lock = self.store.acquire()
        try:
            with self.assertRaises(BusyError):
                ManualStore(self.store.path).acquire()
        finally:
            lock.close()
        self.store.acquire().close()

    def test_search_overlays_participation_without_enrolling_remote_results(self):
        docs = [dict(docid=d,title=t,url=f"https://doc.weixin.qq.com/smartsheet/{d}")
                for d,t in (("a","甲公司"),("b","内部总表"),("fresh","新公司"),("other","其他"))]
        self.tr.search_documents = lambda q,c: dict(items=docs,next_cursor=None)
        def statuses():
            return {d["docid"]:d["status"] for d in self.app.search({})["items"]}
        self.assertEqual(statuses(),{"a":"active","b":"target","fresh":"available","other":"available"})
        self.store.set_ignored("fresh",True)
        self.store.set_enabled(1,False)
        self.assertEqual(statuses()["fresh"],"ignored")
        self.assertEqual(statuses()["a"],"paused")
        with self.assertRaises(ValueError):
            self.store.set_ignored("a",True,expected_status="available")
        self.assertEqual(self.store.ignored_docids(),ManualStore(self.store.path).ignored_docids())
        with self.assertRaises(ValueError):
            self.app.select_clients({})
        self.assertEqual(len(self.app.state()["clients"]),1)
        with self.assertRaises(ValueError):
            self.store.set_ignored("b",True)
        self.store.set_ignored("fresh",False)
        self.assertEqual(statuses()["fresh"],"available")
        self.assertEqual(self.tr.writes,[])

    def test_disabled_enrollment_preserves_bindings_and_decisions(self):
        self.store.finish_add(1,"rA","rB")
        detail = dict(kind="review",source_id="rA",target_id="rB",code="missing_b",message="请核对 B 行")
        self.store.update_reviews(1,[detail],False)
        self.store.set_ignored("a",True)
        self.assertEqual(self.app.state()["clients"],[])
        self.assertEqual(self.app.state()["reviews"],[])
        with self.assertRaises(ValueError):
            self.app.select_clients({"client_ids":[1]})
        self.assertEqual(self.store.claimed_targets(self.store.setting("target")),{"rB"})
        with self.assertRaises(ValueError):
            self.store.set_enabled(1,True)
        self.store.set_ignored("a",False)
        self.assertEqual(self.store.clients(),[])
        ref = self.store.detached_refs()["a"]
        with self.assertRaises(ValueError):
            self.store.register({**ref,"sheet_id":"different"})
        self.assertEqual(self.store.register(ref),1)
        self.assertEqual(self.store.bindings(1),{"rA":"rB"})
        self.assertEqual(len(self.app.state()["reviews"]),1)

    def test_search_outage_distinguishes_local_matches(self):
        def fail(query,cursor):
            raise CliError("企微读取失败")
        self.tr.search_documents = fail
        page = self.app.search(dict(query="甲"))
        self.assertEqual([d["source"] for d in page["items"]],["local"])
        self.assertIn("企微搜索未完成",page["notice"])
        with self.assertRaises(CliError):
            self.app.search(dict(cursor="more"))

    def test_scope_uses_selected_tab_and_rejects_dashboard(self):
        doc = self.tr.inspect_document("a")
        doc["sheets"].append({"id":"dash","title":"仪表盘","type":"dashboard"})
        self.assertEqual(sheet_ref(doc,"https://doc.weixin.qq.com/smartsheet/a?tab=tab")["sheet_id"],"tab")
        with self.assertRaises(ValueError):
            sheet_ref(doc,"https://doc.weixin.qq.com/smartsheet/a?tab=dash")
        self.assertEqual(json.loads(json.dumps(self.app.state()))["template"]["title"],"甲公司")
