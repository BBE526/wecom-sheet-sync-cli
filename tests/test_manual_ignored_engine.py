import copy
import unittest

from test_manual_engine import FakeStore, FakeTransport, column
from wecom_sheet_sync.constants import PRIORITY_TITLE
from wecom_sheet_sync.manual_engine import sync_client


class IgnoredFeedbackTests(unittest.TestCase):
    def setUp(self):
        self.store = FakeStore()
        self.tr = FakeTransport()
        self.client = {"id": 1, "name": "甲公司", "a": {"docid": "a"}, "b": {"docid": "b"}}
        self.a, self.b = self.tr.data["a"], self.tr.data["b"]

    def sync(self, apply=False):
        return sync_client(self.store, self.tr, self.client, apply)

    def test_existing_pair_stays_claimed_and_edits_do_not_resume_sync(self):
        self.a["ignored"] = {"描述": "原稿"}
        self.a["other"] = {"描述": "原稿"}
        self.b["old"] = {"企业名称": "甲公司", "描述": "历史反馈", "处理回复": "已有回复"}
        self.store.maps[1, "ignored"] = "old"
        self.store.ignored.add((1, "ignored"))
        for apply in (False, True):
            self.a["ignored"]["描述"] += "修改"
            report = self.sync(apply)
            self.assertEqual((report["counts"]["ignored"], report["counts"]["added"], report["counts"]["review"]), (1, 1, 0))
            ignored = next(d for d in report["details"] if d["kind"] == "ignored")
            self.assertEqual((ignored["source_id"], ignored["target_id"]), ("ignored", "old"))
            self.assertNotIn("原稿", str(ignored))
            self.assertNotIn("处理回复", self.a["ignored"])
            self.assertEqual(self.b["old"]["描述"], "历史反馈")
        self.assertEqual(self.tr.writes, [("add", "new1")])
        self.store.ignored.clear()
        self.assertEqual(self.sync(True)["counts"]["updated_a"], 1)
        self.assertEqual(self.b["old"]["描述"], self.a["ignored"]["描述"])
        self.assertEqual(self.a["ignored"]["处理回复"], "已有回复")

    def test_unmatched_skip_does_not_backfill_defaults_or_skip_same_text_elsewhere(self):
        self.client["customer_defaults"] = True
        for schema in self.tr.schemas.values():
            schema.append(column(PRIORITY_TITLE, "single_select", ["一般"]))
            status = next(f for f in schema if f["field_title"] == "状态")
            status["property_single_select"]["options"].append({"text": "未处理"})
        self.a.update({rid: {"描述": "同样的描述"} for rid in ("ignore", "keep", "seed")})
        self.b["candidate"] = {"企业名称": "甲公司", "描述": "旧反馈"}
        self.store.exclusions.add((1, "seed"))
        self.store.ignored.add((1, "ignore"))
        self.store.ignored.add((2, "keep"))
        for apply in (False, True):
            report = self.sync(apply)
            self.assertEqual({d["source_id"]: d["kind"] for d in report["details"]},
                             {"seed": "excluded", "ignore": "ignored", "keep": "review"})
            self.assertEqual(next(d for d in report["details"] if d["kind"] == "review")["code"], "historical_match")
            self.assertFalse(self.tr.writes)
        del self.b["candidate"]
        original = copy.deepcopy(self.a["ignore"])
        result = self.sync(True)
        self.assertEqual((result["counts"]["added"], result["counts"]["filled_defaults"]), (1, 1))
        self.assertEqual(self.a["ignore"], original)
        self.assertEqual(self.tr.writes, [("update", "keep"), ("add", "new1")])

    def test_missing_source_review_identifies_b_and_ignore_survives_its_edits(self):
        self.store.maps[1, "deleted-a"] = "kept-b"
        self.b["kept-b"] = {"企业名称": "甲公司", "描述": "留在总表的反馈"}
        review = self.sync()["details"][0]
        self.assertEqual(review["code"], "missing_a")
        self.assertEqual(review["source_label"], "B 行 留在总表的反馈 · kept-b")
        self.store.ignored.add((1, "deleted-a"))
        self.b["kept-b"]["描述"] = "另一版内容"
        for apply in (False, True):
            self.assertEqual([d["kind"] for d in self.sync(apply)["details"]], ["ignored"])
        self.assertFalse(self.tr.writes)
        self.store.ignored.clear()
        del self.b["kept-b"]
        self.assertEqual(self.sync()["details"][0]["source_label"], "B 行 kept-b")

    def test_uncertain_writes_still_require_verification(self):
        self.a["r"] = {"描述": "此前写入未核实"}
        self.store.intents.add((1, "r"))
        self.store.ignored.add((1, "r"))
        for apply in (False, True):
            result = self.sync(apply)
            self.assertEqual(result["counts"]["ignored"], 0)
            self.assertEqual(result["details"][0]["code"], "uncertain_add")
            self.assertEqual(self.store.intents, {(1, "r")})
            self.assertFalse(self.tr.writes)
