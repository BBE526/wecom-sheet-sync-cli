"""Shared dropdowns through the production planner, local database and job entry point."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from test_manual_console import ConsoleTransport
from test_manual_engine import column
from wecom_sheet_sync.constants import PRIORITY_TITLE, TOPIC_TITLE
from wecom_sheet_sync.manual_app import ManualApp
from wecom_sheet_sync.manual_store import ManualStore


def option(label):
    return [{"text": label}] if label else []


class SharedFieldIntegrationTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "local.sqlite3"
        self.transport = ConsoleTransport()
        for schema in self.transport.schemas.values():
            schema.extend([column(TOPIC_TITLE, "single_select", ["BUG", "需求", "其他"]),
                           column(PRIORITY_TITLE, "single_select", ["一般", "高", "低"])])
        self.reopen()
        self.app.configure("a", "b")

    def reopen(self):
        self.store = ManualStore(self.path)
        self.app = ManualApp(self.store, lambda: self.transport)

    def job(self, kind, **body):
        jid = self.app.start(kind, body, background=False)
        job = next(j for j in self.store.jobs() if j["id"] == jid)
        self.assertEqual(job["status"], "done", job)
        return job["results"]

    def add_pair(self, topic="", priority="一般"):
        self.store.finish_add(1, "row-a", "row-b")
        a = {"描述": "反馈", TOPIC_TITLE: option(topic), PRIORITY_TITLE: option(priority)}
        b = {**deepcopy(a), "企业名称": "甲公司"}
        self.transport.data["a"]["row-a"] = a
        self.transport.data["b"]["row-b"] = b
        return a, b

    def conflict_values(self):
        review, = self.app.state()["reviews"]
        self.assertEqual(review["code"], "field_conflict")
        return {item["title"]: (item["a"], item["b"]) for item in review["conflicts"]}

    def test_old_pair_learns_equal_values_after_upgrade_and_syncs_both_directions(self):
        a, b = self.add_pair()
        with self.store.db() as db:
            db.execute("DROP TABLE field_baselines")
            db.execute("PRAGMA user_version=2")
        self.reopen()
        self.assertEqual(self.store.bindings(1), {"row-a": "row-b"})
        self.assertEqual(self.job("preview")[0]["counts"]["review"], 0)
        self.assertFalse(self.transport.writes)
        self.reopen()

        b[TOPIC_TITLE] = option("需求")
        a[PRIORITY_TITLE] = option("高")
        counts = self.job("preview")[0]["counts"]
        self.assertEqual((counts["updated_a"], counts["updated_b"], counts["review"]), (1, 1, 0))
        self.assertFalse(self.transport.writes)
        self.job("sync")
        self.assertEqual(a[TOPIC_TITLE], [{"text": "需求", "id": "a需求"}])
        self.assertEqual(b[PRIORITY_TITLE], [{"text": "高", "id": "b高"}])

        self.reopen()
        a[TOPIC_TITLE] = []
        b[PRIORITY_TITLE] = option("低")
        self.job("sync")
        self.assertEqual(b[TOPIC_TITLE], [])
        self.assertEqual(a[PRIORITY_TITLE], [{"text": "低", "id": "a低"}])
        self.transport.writes.clear()
        self.assertEqual(self.job("sync")[0]["counts"]["unchanged"], 1)
        self.assertFalse(self.transport.writes)

    def test_first_observation_disagrees_and_both_edits_are_reported_without_overwrite(self):
        a, b = self.add_pair("BUG")
        b[TOPIC_TITLE] = option("需求")
        b[PRIORITY_TITLE] = option("高")
        self.job("sync")
        self.assertEqual(self.conflict_values(),
                         {TOPIC_TITLE: ("BUG", "需求"), PRIORITY_TITLE: ("一般", "高")})
        self.assertFalse(self.transport.writes)

        a[TOPIC_TITLE] = option("需求")
        a[PRIORITY_TITLE] = option("高")
        self.job("preview")
        self.assertEqual(self.app.state()["reviews"], [])
        b[TOPIC_TITLE] = option("BUG")
        a[TOPIC_TITLE] = option("其他")
        b[PRIORITY_TITLE] = []
        self.job("sync")
        self.assertEqual(self.conflict_values(), {TOPIC_TITLE: ("其他", "BUG")})
        self.assertEqual(a[TOPIC_TITLE], option("其他"))
        self.assertEqual(b[TOPIC_TITLE], option("BUG"))
        self.assertEqual(a[PRIORITY_TITLE], [])

    def test_new_pair_accepts_first_b_topic_immediately_after_an_empty_initial_topic(self):
        self.transport.data["a"]["row-a"] = {"描述": "反馈", PRIORITY_TITLE: option("一般")}
        self.job("sync")
        bid = self.store.bindings(1)["row-a"]
        self.reopen()
        self.transport.data["b"][bid][TOPIC_TITLE] = option("BUG")
        counts = self.job("sync")[0]["counts"]
        self.assertEqual((counts["updated_a"], counts["review"]), (1, 0))
        self.assertEqual(self.transport.data["a"]["row-a"][TOPIC_TITLE][0]["text"], "BUG")

    def test_same_row_ids_on_different_b_do_not_inherit_each_others_values(self):
        _, b = self.add_pair("BUG")
        self.job("preview")
        self.transport.names["b2"] = "另一个总表"
        self.transport.schemas["b2"] = deepcopy(self.transport.schemas["b"])
        self.transport.data["b2"] = {"row-b": {**deepcopy(b), TOPIC_TITLE: option("其他")}}
        self.job("add_target", url="b2", target_id="b")
        self.store.select_target("b")
        self.store.move_clients([1], "b2", "b")
        self.store.select_target("b2")
        self.store.finish_add(1, "row-a", "row-b")
        self.job("sync")
        self.assertEqual(self.conflict_values(), {TOPIC_TITLE: ("BUG", "其他")})
        self.assertEqual(self.transport.writes, [])
        self.store.move_clients([1], "b", "b2")
        self.store.select_target("b")
        b[TOPIC_TITLE] = option("需求")
        self.assertEqual(self.job("sync")[0]["counts"]["updated_a"], 1)
        self.assertEqual(self.transport.data["a"]["row-a"][TOPIC_TITLE][0]["text"], "需求")

    def test_rebinding_to_another_b_row_forgets_the_previous_pairs_values(self):
        _, b = self.add_pair("BUG")
        self.job("preview")
        self.transport.data["b"]["replacement"] = {**deepcopy(b), TOPIC_TITLE: option("需求")}
        self.store.finish_add(1, "row-a", "replacement")
        self.job("sync")
        self.assertEqual(self.conflict_values(), {TOPIC_TITLE: ("BUG", "需求")})
        self.assertEqual(self.transport.writes, [])
