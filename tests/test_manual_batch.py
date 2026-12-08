from contextlib import closing
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from wecom_sheet_sync.manual_app import ManualApp
from wecom_sheet_sync.manual_batch import MAX_SELECTIONS, register_selected
from wecom_sheet_sync.manual_store import ManualStore


def document(docid, title, sheets=("s1",)):
    return dict(docid=docid, title=title,
                sheets=[dict(id=tab, title=f"反馈 {tab}", type="smartsheet") for tab in sheets]
                       + [dict(id="dashboard", title="仪表盘", type="dashboard")])


class BatchTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        store = ManualStore(Path(tmp.name) / "manual.sqlite3")
        self.app = ManualApp(store)
        source = dict(docid="source", name="甲公司", sheet_id="s1", sheet_title="反馈 s1",
                      url="https://doc.weixin.qq.com/smartsheet/source?tab=s1&viewId=view1")
        target = dict(docid="target", name="内部总表", sheet_id="s1", sheet_title="总表")
        store.initialise(target, source, source, [("rowA", "rowB")])
        self.docs = {
            "fresh": document("fresh","乙公司"),
            "multi": document("multi","丙公司",("d1","d2")),
            "extra": document("extra","丁公司"),
        }
        store.remember_documents([dict(docid=doc["docid"], title=doc["title"],
                                       url="https://doc.weixin.qq.com/smartsheet/" + doc["docid"])
                                  for doc in self.docs.values()])
        self.tr = Mock(spec=["inspect_document"])
        self.tr.inspect_document.side_effect = lambda k: self.docs[k]

    def register(self, *picks):
        store = self.app.store
        with closing(store.acquire()):
            jid = store.new_job("register_batch")
            register_selected(self.app, jid, {"selections": list(picks)}, self.tr)
        return next(j for j in store.jobs() if j["id"] == jid)

    def test_retry_preserves_paused_clients_and_excludes_unselected(self):
        store = self.app.store
        store.set_enabled(1, False)
        store.set_ignored("extra", True)
        job = self.register({"docid":"fresh"}, {"docid":"source"}, {"docid":"fresh"})
        self.assertEqual(job["status"], "done")
        self.assertEqual([(r["docid"],r["status"],r["enabled"]) for r in job["results"]],
                         [("fresh","registered",True), ("source","existing",False)])
        self.tr.inspect_document.assert_called_once_with("fresh")
        self.assertEqual(self.register({"docid":"fresh"})["results"][0]["status"], "existing")
        self.assertEqual({c["a"]["docid"] for c in store.clients()}, {"source","fresh"})
        self.assertEqual(store.bindings(1), {"rowA":"rowB"})

    def test_explicit_choice_for_multiple_tabs_and_retry(self):
        job = self.register({"docid":"fresh"}, {"docid":"multi"}, {"docid":"target"})
        self.assertEqual(job["status"], "partial")
        self.assertEqual([r["status"] for r in job["results"]], ["registered","needs_sheet","failed"])
        self.assertEqual([o["id"] for o in job["results"][1]["choices"]], ["d1","d2"])
        self.assertEqual(self.register({"docid":"multi", "sheet_id":"dashboard"})["results"][0]["status"], "needs_sheet")
        resolved = self.register({"docid":"multi", "sheet_id":"d2"})
        self.assertEqual(resolved["status"], "done")
        self.assertEqual(self.app.store.clients()[-1]["a"]["sheet_id"], "d2")
        retry = self.register({"docid":"multi", "sheet_id":"d1"})
        self.assertEqual(retry["results"][0]["status"], "failed")
        self.assertEqual(self.app.store.clients()[-1]["a"]["sheet_id"], "d2")

    def test_colliding_titles_do_not_arbitrarily_claim_a_company(self):
        self.docs["extra"]["title"] = "乙公司"
        self.docs["multi"]["title"] = "甲公司"
        job = self.register({"docid":"fresh"}, {"docid":"extra"}, {"docid":"multi"})
        self.assertEqual([r["status"] for r in job["results"]], ["failed"] * 3)
        self.assertEqual(len(self.app.store.clients()), 1)

    def test_ignored_stale_selection_and_unreadable_doc_do_not_stop_other_picks(self):
        self.app.store.set_ignored("extra", True)
        job = self.register({"docid":"extra"}, {"docid":"absent"}, {"docid":"fresh"})
        self.assertEqual([r["status"] for r in job["results"]], ["failed","failed","registered"])
        self.assertEqual([c.args[0] for c in self.tr.inspect_document.call_args_list], ["absent","fresh"])

    def test_rejoining_detached_doc_uses_original_tab_and_row_bindings(self):
        store = self.app.store
        self.docs["source"] = document("source", "甲公司", ("different","s1"))
        store.set_ignored("source", True)
        self.assertEqual(self.register({"docid":"source"})["results"][0]["status"], "failed")
        self.tr.inspect_document.assert_not_called()
        store.set_ignored("source", False)
        self.assertEqual(self.register({"docid":"source","sheet_id":"different"})["results"][0]["status"], "failed")
        self.assertEqual(store.clients(), [])
        result = self.register({"docid":"source"})["results"][0]
        self.assertEqual((result["status"],result["client_id"]), ("registered",1))
        self.assertEqual(store.clients()[0]["a"]["sheet_id"], "s1")
        self.assertEqual(store.clients()[0]["a"]["view_id"], "view1")
        self.assertEqual(store.bindings(1), {"rowA":"rowB"})

    def test_missing_original_child_cannot_fall_back_to_similarly_named_tab(self):
        store = self.app.store
        self.docs["source"] = document("source", "甲公司", ("newID",))
        self.docs["source"]["sheets"][0]["title"] = "反馈 s1"
        store.set_ignored("source", True)
        store.set_ignored("source", False)
        row = self.register({"docid":"source"})["results"][0]
        self.assertEqual(row["status"], "failed")
        self.assertIn("找不到原先接入的子表", row["message"])
        self.assertEqual(store.clients(), [])
        self.assertEqual(store.bindings(1), {"rowA":"rowB"})

    def test_request_validation_precedes_enrollment(self):
        for bad in (
            [{"docid":"fresh"}, {"docid":"fresh","sheet_id":"d2"}],
            [{"docid":"fresh"}] * (MAX_SELECTIONS + 1),
            [{"docid":"fresh"}, {"docid":"https://other.test/doc"}], [], ["fresh"],
        ):
            with self.subTest(bad=len(bad)), self.assertRaises(ValueError):
                self.register(*bad)
        self.tr.inspect_document.assert_not_called()
        self.assertEqual(len(self.app.store.clients()), 1)

    def test_mismatched_remote_identity_and_dashboard_only_are_rejected(self):
        self.docs["fresh"] = document("otherdoc", "乙公司")
        self.docs["extra"] = document("extra", "丁公司", ())
        job = self.register({"docid":"fresh"}, {"docid":"extra"})
        self.assertEqual([r["status"] for r in job["results"]], ["failed","failed"])
        self.assertEqual(len(self.app.store.clients()), 1)
