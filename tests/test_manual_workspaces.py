import copy
import json
from contextlib import closing
from http.server import ThreadingHTTPServer
from pathlib import Path
import tempfile
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from test_manual_console import ConsoleTransport
from wecom_sheet_sync.manual import handler
from wecom_sheet_sync.manual_app import ManualApp
from wecom_sheet_sync.manual_store import ManualStore


class WorkspaceIntegrationTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = ManualStore(Path(directory.name) / "work.sqlite3")
        self.tr = ConsoleTransport()
        self.tr.names.update(second="第二总表", fresh="新客户")
        self.tr.schemas["second"] = copy.deepcopy(self.tr.schemas["b"])
        self.tr.data["second"] = {}
        self.tr.search_documents = lambda q,c: dict(items=[],next_cursor=None)
        self.app = ManualApp(self.store,lambda:self.tr)
        self.app.configure("a","b")

    def job(self, kind, **body):
        jid = self.app.start(kind,body,background=False)
        return next(j for j in self.store.jobs() if j["id"] == jid)

    def test_switch_browse_reassign_sync_then_resume_original_pair(self):
        self.tr.data["a"]["r1"] = {"描述":"测试反馈"}
        self.assertEqual(self.job("sync",target_id="b")["results"][0]["counts"]["added"],1)
        first_id = self.store.bindings(1)["r1"]
        self.assertEqual(self.job("add_target",url="second",target_id="b")["status"],"done")
        state = self.app.state()
        self.assertEqual(state["clients"],[])
        self.assertEqual(state["all_clients"][0]["target_id"],"b")
        self.assertTrue(state["target"]["checked_at"])
        self.assertEqual({d["docid"]:d["status"] for d in self.app.search({})["items"]},
                         {"a":"other","b":"target","second":"target"})
        self.assertTrue(all(j["kind"] != "sync" for j in state["jobs"]))
        self.assertEqual(self.job("sync",target_id="second",client_ids=[1])["status"],"failed")
        self.store.select_target("b")
        self.store.move_clients([1],"second","b")
        self.store.select_target("second")
        self.tr.data["a"]["r1"]["描述"] = "第二总表的反馈"
        self.assertEqual(self.job("sync",target_id="second")["results"][0]["counts"]["added"],1)
        self.assertEqual(self.tr.data["b"][first_id]["描述"],"测试反馈")
        self.store.move_clients([1],"b","second")
        self.store.select_target("b")
        self.assertEqual(self.store.bindings(1),{"r1":first_id})
        self.assertEqual(self.job("sync",target_id="b")["results"][0]["counts"]["updated_b"],1)
        self.assertEqual(len(self.tr.data["b"]),1)

    def test_can_reclassify_ignored_sheet_with_explicit_current_state(self):
        self.store.remember_documents([{"docid":"fresh","title":"新客户","url":"https://doc.weixin.qq.com/smartsheet/fresh"}])
        self.store.set_ignored_many([{"docid":"fresh","expected_status":"available"}],True)
        picks=[{"docid":"fresh","expected_status":"available"}]
        self.assertEqual(self.job("register_batch",selections=picks)["results"][0]["status"],"failed")
        picks[0]["expected_status"] = "ignored"
        self.assertEqual(self.job("register_batch",selections=picks)["results"][0]["status"],"registered")
        self.assertNotIn("fresh",self.app.state()["ignored_docids"])

    def http_client(self):
        server=ThreadingHTTPServer(("127.0.0.1",0),handler(self.app))
        threading.Thread(target=server.serve_forever,daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        def post(path,body):
            req=Request(f"http://127.0.0.1:{server.server_port}"+path,
                        data=json.dumps(body).encode(),headers={"Content-Type":"application/json"})
            try:
                with urlopen(req,timeout=5) as response:
                    return response.status,json.load(response)
            except HTTPError as err:
                with closing(err):
                    return err.code,json.load(err)
        return post

    def test_http_rejects_stale_writes_and_clears_only_finished_jobs_in_current_b(self):
        self.job("preview")
        self.job("add_target",url="second",target_id="b")
        post = self.http_client()
        self.assertEqual(post("/api/clients/move",dict(client_ids=[1],destination="second",target_id="b"))[0],409)
        self.assertEqual(post("/api/jobs",dict(kind="sync",client_ids=[1],target_id="b"))[0],409)
        self.assertEqual(post("/api/reviews/clear",dict(target_id="b"))[0],409)
        self.assertEqual(post("/api/jobs/clear",{})[0],409)
        with closing(self.store.acquire()):
            running=self.store.new_job("preview")
            self.store.progress(running,"running","读取中")
            status,body=post("/api/jobs/clear",dict(target_id="second"))
            self.assertEqual((status,body["count"]),(200,1))
            self.assertEqual([j["id"] for j in self.store.jobs()],[running])
            self.store.progress(running,"done","完成")
        self.assertEqual(post("/api/targets/select",dict(target_id="second",docid="b"))[0],200)
        self.assertEqual([j["kind"] for j in self.store.jobs()],["preview"])

    def test_pending_summary_reads_a_paused_linked_sheet_without_mutating_the_workspace(self):
        self.tr.data["a"] = {"new":{"描述":"尚未处理"}, "skip":{"描述":"忽略的反馈"}}
        self.store.update_reviews(1,[dict(kind="review",source_id="skip",code="historical_match",message="待匹配")],False)
        review, = self.store.reviews()
        self.store.ignore_review(review["id"],1,"skip","historical_match")
        self.store.set_enabled(1,False)
        before = self.app.state()
        post = self.http_client()
        payload = dict(client_id=1,target_id="b")
        status, report = post("/api/pending/table",payload)
        self.assertEqual((status,report["client_id"],report["target_id"]),(200,1,"b"))
        self.assertEqual(report["buckets"],[{"date":None,"unhandled":0,"blank":1}])
        self.assertTrue(report["checked_at"])
        self.assertEqual(self.app.state(),before)
        self.assertEqual(self.tr.writes,[])
        self.job("add_target",url="second",target_id="b")
        self.assertEqual(post("/api/pending/table",payload)[0],409)
        self.assertEqual(post("/api/pending/table",dict(client_id=1,target_id="second"))[0],400)

    def test_pending_summary_drops_response_when_b_switches_during_cli_read(self):
        self.job("add_target",url="second",target_id="b")
        self.store.select_target("b")
        read = self.tr.rows
        def change_workspace(*args,**kwargs):
            self.store.select_target("second")
            return read(*args,**kwargs)
        self.tr.rows = change_workspace
        status, response = self.http_client()("/api/pending/table",dict(client_id=1,target_id="b"))
        self.assertEqual(status,409)
        self.assertNotIn("buckets",response)

    def test_intentionally_deleted_source_stays_ignored_until_restored(self):
        self.store.finish_add(1,"removed","existing")
        self.tr.data["b"]["existing"] = {"企业名称":"甲公司","描述":"应保留的历史反馈"}
        self.job("preview")
        row, = self.app.state()["reviews"]
        self.assertEqual(row["code"],"missing_a")
        self.assertIn("ignore",{item["value"] for item in row["actions"]})
        post = self.http_client()
        payload = dict(target_id="b", client_id=1, source="removed", code="missing_a")
        ignore_url = f'/api/reviews/{row["id"]}/ignore'
        self.assertEqual(post(ignore_url,{**payload,"source":"wrong"})[0],400)
        self.assertEqual(post(ignore_url,{**payload,"target_id":"second"})[0],409)
        with closing(self.store.acquire()):
            self.assertEqual(post(ignore_url,payload)[0],409)
        self.assertEqual(post(ignore_url,payload)[0],200)
        state = self.app.state()
        self.assertEqual(state["reviews"],[])
        rule, = state["ignored_reviews"]
        self.assertEqual(rule["source"],"removed")
        self.assertEqual(post("/api/reviews/clear",{"target_id":"b"})[0],200)
        counts = self.job("sync")["results"][0]["counts"]
        self.assertEqual((counts["ignored"],counts["review"]),(1,0))
        self.assertFalse(self.tr.writes)
        self.assertEqual(self.store.bindings(1),{"removed":"existing"})
        restore_url = f'/api/ignored-reviews/{rule["id"]}/restore'
        self.assertEqual(post(restore_url,{**payload,"target_id":"second"})[0],409)
        self.assertEqual(post(restore_url,payload)[0],200)
        self.assertEqual(self.app.state()["ignored_reviews"],[])
        self.assertEqual(self.job("preview")["results"][0]["counts"]["review"],1)
        self.assertEqual(self.app.state()["reviews"][0]["source"],"removed")
