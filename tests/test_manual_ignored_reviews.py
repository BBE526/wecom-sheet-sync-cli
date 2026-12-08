from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from test_manual_targets import ref
from wecom_sheet_sync.manual_store import ManualStore


def issue(source, code="missing_a", **detail):
    return dict(kind="review", code=code, source_id=source, message="核对记录", **detail)


class IgnoredReviewStoreTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "local.sqlite3"
        self.store = ManualStore(self.path)
        self.store.initialise(ref("b"),ref("a"),ref("a"),[("r1","b1")])

    def test_ignored_identity_survives_restart_and_cannot_cross_workspaces(self):
        s = self.store
        details = [issue("r1",target_label="旧反馈"),issue("r2","historical_match")]
        s.update_reviews(1,details,False)
        r = next(r for r in s.reviews() if r["source"]=="r1")
        with self.assertRaises(ValueError):
            s.ignore_review(r["id"],1,"r2",r["code"])
        with self.assertRaises(ValueError):
            s.ignore_review(r["id"],1,"r1","missing_b")
        s.ignore_review(r["id"],1,"r1",r["code"])
        self.assertEqual(s.reviews()[0]["source"],"r2")
        self.assertEqual(s.clear_reviews(),1)
        s = ManualStore(self.path)
        s.update_reviews(1,details,False)
        self.assertEqual([r["source"] for r in s.reviews()],["r2"])
        rule, = s.ignored_reviews()
        self.assertEqual((rule["target"],rule["preview"],rule["client_id"]),("b1","旧反馈",1))
        self.assertEqual(s.bindings(1),{"r1":"b1"})
        another = s.register(ref("another"))
        self.assertEqual(s.ignored_review_sources(another),set())
        s.add_target(ref("other-b"))
        s.select_target("b")
        s.move_clients([1],"other-b","b")
        self.assertEqual(s.ignored_reviews(),[])
        s.select_target("other-b")
        self.assertEqual(s.ignored_review_sources(1),set())
        with self.assertRaises(ValueError):
            s.restore_ignored_review(rule["id"],1,"r1")
        s.move_clients([1],"b","other-b")
        s.select_target("b")
        self.assertEqual(s.ignored_review_sources(1),{"r1"})
        s.restore_ignored_review(rule["id"],1,"r1")
        s.update_reviews(1,details,False)
        fresh = next(r for r in s.reviews() if r["source"]=="r1")
        self.assertNotEqual(fresh["id"],r["id"])
        with self.assertRaises(ValueError):
            s.ignore_review(r["id"],1,"r1",r["code"])
        s.ignore_review(fresh["id"],1,"r1",fresh["code"])
        with self.assertRaises(ValueError):
            s.restore_ignored_review(rule["id"],1,"r1")

    def test_only_row_matching_decisions_are_ignorable(self):
        s = self.store
        s.begin_add(1,"pending")
        eligible = {"missing_a","missing_b","empty_a","empty_b","historical_match"}
        details = [issue(code,code) for code in eligible]
        details.extend([issue("","missing_b"),issue("pending","historical_match"),
                        issue("bad","read_error"),issue("write","uncertain_add")])
        s.update_reviews(1,details,False)
        for r in s.reviews():
            allowed = r["source"] in eligible
            self.assertEqual("ignore" in [a["value"] for a in r["actions"]],allowed)
            if not allowed:
                with self.assertRaises(ValueError):
                    s.ignore_review(r["id"],r["client_id"],r["source"],r["code"])
        self.assertEqual(s.pending(1),{"pending"})

    def test_upgrade_from_v1_preserves_old_ids_and_pairs(self):
        s = self.store
        with s.db() as db:
            db.execute("DROP TABLE field_baselines")
            db.execute("DROP TABLE ignored_reviews")
            db.execute("DROP TABLE reviews")
            db.execute("""CREATE TABLE reviews (target_id TEXT NOT NULL,id INTEGER PRIMARY KEY,client INTEGER NOT NULL,
                       source TEXT NOT NULL,code TEXT NOT NULL,detail TEXT NOT NULL,UNIQUE(target_id,client,source,code))""")
            db.execute("""INSERT INTO reviews VALUES ('b',17,1,'r1','missing_a','{"message":"核对记录"}')""")
            db.execute("PRAGMA user_version=1")
        for _ in range(2):
            s = ManualStore(self.path)
            self.assertEqual(s.ignored_reviews(),[])
            self.assertEqual(s.reviews()[0]["id"],17)
            self.assertEqual(s.bindings(1),{"r1":"b1"})
        s.ignore_review(17,1,"r1","missing_a")
        s.restore_ignored_review(s.ignored_reviews()[0]["id"],1,"r1")
        s.update_reviews(1,[issue("r1")],False)
        self.assertGreater(s.reviews()[0]["id"],1 << 48)
