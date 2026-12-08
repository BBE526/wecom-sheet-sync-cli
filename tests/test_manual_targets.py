"""User-visible ownership and ledger isolation across B workspaces."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from wecom_sheet_sync.manual_store import ManualStore


def ref(docid):
    return dict(docid=docid, name=docid, sheet_id="sheet", sheet_title="反馈", view_id="",
                url=f"https://doc.weixin.qq.com/smartsheet/{docid}?tab=sheet")


def review(source):
    return dict(kind="review", code="missing_b", source_id=source,
                evidence="evidence", message="B 表中没有原行")


class WorkspaceStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "workspace.sqlite"
        self.a,self.b,self.c = map(ref, ("a","b","c"))
        self.s = ManualStore(self.path)
        self.s.initialise(self.b,self.a,self.a,[("row","original")])

    def test_browsing_moving_and_switching_back(self):
        s = self.s
        s.update_reviews(1,[review("first"),review("operator")],True,dict(review=2))
        stale = next(r for r in s.reviews() if r["source"]=="first")
        approved = next(r for r in s.reviews() if r["source"]=="operator")
        s.decide(approved,"create",None)
        s.begin_add(1,"uncertain")
        s.set_enabled(1,False)
        before, = s.clients()
        s.add_target(self.c)
        self.assertEqual(s.clients(),[])
        with self.assertRaises(ValueError):
            s.set_enabled(1,True)
        self.assertEqual(s.all_clients()[0]["target_id"],"b")
        new = s.register(ref("another"))
        s.finish_add(new,"different","original")  # Remote row IDs may coincide across B files.
        self.assertEqual(s.claimed_targets(self.c),{"original"})
        s.select_target("b")
        s.move_clients([1],"c","b")
        self.assertEqual(s.claimed_targets(self.b),{"original"})
        s.select_target("c")
        self.assertFalse(s.client(1)["enabled"])
        self.assertEqual(s.bindings(1),{})
        self.assertIsNone(s.client(1)["last_check"])
        self.assertIsNone(s.client(1)["last_run"])
        self.assertEqual(s.pending(1),set())
        self.assertEqual(s.approved_sources(1),set())
        self.assertEqual(s.reviews(),[])
        with self.assertRaises(ValueError):
            s.decide(stale,"bind","other")
        s.finish_add(1,"row","separate")
        s.update_reviews(1,[review("first")],True,dict(review=1))
        s.clear_reviews()
        s.move_clients([1],"b","c")
        s.select_target("b")
        self.assertEqual(s.client(1),before)
        self.assertEqual(s.bindings(1),{"row":"original"})
        self.assertEqual(s.pending(1),{"uncertain"})
        self.assertTrue(s.allow_new(1,"operator","missing_b","evidence"))
        self.assertEqual([r["source"] for r in s.reviews()],["first"])

    def test_batch_and_reenrollment_rollback(self):
        s=self.s
        extra=s.register(ref("extra"))
        s.add_target(self.c)
        s.select_target("b")
        with self.assertRaises(ValueError):
            s.move_clients([extra,999],"c","b")
        self.assertEqual(s.client(extra)["target_id"],"b")
        with self.assertRaises(ValueError):
            s.move_clients([extra],"c","c")
        items=[dict(docid="a", expected_status="active"),dict(docid="bad", expected_status="active")]
        with self.assertRaises(ValueError):
            s.set_ignored_many(items,True)
        self.assertTrue(s.client(1)["enabled"])
        self.assertEqual(s.ignored_docids(),set())
        s.set_ignored("a",True)
        self.assertEqual(s.claimed_targets(self.b),{"original"})
        s.select_target("c")
        self.assertEqual(s.ignored_docids(),{"a"})
        # The explicit "associate" operation in the ignored view can reenroll directly.
        self.assertEqual(s.register(self.a),1)
        self.assertEqual(s.ignored_docids(),set())
        self.assertEqual(s.claimed_targets(self.b),{"original"})
        self.assertEqual(s.client(1)["target_id"],"c")
        self.assertEqual(s.bindings(1),{})
        s.move_clients([1],"b","c")
        s.select_target("b")
        self.assertEqual(s.bindings(1),{"row":"original"})
        with self.assertRaises(ValueError):
            s.register(self.c)
        with self.assertRaises(ValueError):
            s.add_target(self.a)

    def test_scoped_job_clear_and_creation_resume(self):
        s=self.s
        s.save_customer_creation("客户",{"docid":"partial"})
        first = s.new_job("preview")
        s.progress(first,"done","完成")
        add = s.new_job("target")
        s.add_target(self.c,job_id=add)
        s.progress(add,"done","完成")
        with self.assertRaises(ValueError):
            s.customer_creation("客户")
        with self.assertRaises(ValueError):
            s.save_customer_creation("客户",None)
        with self.assertRaises(ValueError):
            s.complete_customer_creation("客户",{**ref("partial"),"name":"客户"},["seed1","seed2"])
        self.assertEqual(s.clients(),[])
        with self.assertRaises(ValueError):
            s.add_target(ref("partial"))
        running = s.new_job("sync")
        with self.assertRaises(ValueError):
            s.clear_jobs(expected_target_id="b")
        self.assertEqual(s.clear_jobs(expected_target_id="c"),1)
        self.assertEqual([r["id"] for r in s.jobs()],[running])
        s.select_target("b")
        self.assertEqual([r["id"] for r in s.jobs()],[first])
        self.assertEqual(s.customer_creation("客户"),{"docid":"partial"})
        self.assertEqual(s.clear_jobs(),1)
        s.select_target("c")
        s.progress(running,"done","完成")
        s.clear_jobs()
        self.assertGreater(s.new_job("new"),running)

    def test_first_target_and_snapshot(self):
        empty=ManualStore(Path(self.tmp.name)/"empty.sqlite")
        jid=empty.new_job("target")
        empty.add_target({**self.b,"checked_at":"yesterday"},job_id=jid)
        empty.refresh_target({**self.b,"name":"新名称"})
        with empty.read_snapshot():
            with empty.read_snapshot():
                self.assertEqual(empty.targets()[0]["checked_at"],"yesterday")
                self.assertEqual(empty.setting("target")["name"],"新名称")
                self.assertEqual([r["id"] for r in empty.jobs()],[jid])
            with empty.db() as db, self.assertRaises(sqlite3.OperationalError):
                db.execute("DELETE FROM targets")

    def test_migrate_realistic_pre_workspace_schema(self):
        path=Path(self.tmp.name)/"legacy.sqlite"
        with closing(sqlite3.connect(path)) as db, db:
            db.executescript("""
                CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE clients (id INTEGER PRIMARY KEY,docid TEXT UNIQUE,name TEXT UNIQUE,ref TEXT,
                                      enabled INTEGER DEFAULT 1,last_run TEXT);
                CREATE TABLE pairs (client INTEGER,source TEXT,target TEXT UNIQUE,PRIMARY KEY(client,source));
                CREATE TABLE pending_add (client INTEGER,source TEXT,PRIMARY KEY(client,source));
                CREATE TABLE approvals (client INTEGER,source TEXT,reason TEXT,PRIMARY KEY(client,source));
                CREATE TABLE reviews (id INTEGER PRIMARY KEY,client INTEGER,source TEXT,code TEXT,detail TEXT);
                CREATE TABLE checks (client INTEGER PRIMARY KEY,value TEXT NOT NULL);
                CREATE TABLE jobs (id INTEGER PRIMARY KEY,kind TEXT,status TEXT,created_at TEXT,message TEXT,results TEXT);
                CREATE TABLE excluded_rows (client INTEGER,source TEXT,PRIMARY KEY(client,source));
                INSERT INTO pairs VALUES (2,'a1','b1'),(2,'sample','b2');
                INSERT INTO excluded_rows VALUES (2,'sample');
                INSERT INTO pending_add VALUES (2,'waiting');
                INSERT INTO approvals VALUES (2,'rebuild','missing_b');
                INSERT INTO reviews VALUES (9,2,'waiting','uncertain_add','{"message":"核对"}');
                INSERT INTO checks VALUES (2,'{"kind":"preview","counts":{"added":1}}');
                INSERT INTO jobs VALUES (7,'sync','done','yesterday','完成','[]');
            """)
            db.execute("INSERT INTO clients VALUES (2,'a','a',?,1,'yesterday')",(json.dumps(self.a),))
            db.executemany("INSERT INTO settings VALUES (?,?)", (("target",json.dumps(self.b)),("template",json.dumps(self.a))))
        for _ in range(2):
            store=ManualStore(path)
            self.assertEqual(store.targets(),[self.b])
            client,=store.clients()
            self.assertEqual((client["target_id"],client["mapped_count"],client["last_run"]),("b",1,"yesterday"))
            self.assertEqual(store.bindings(2),{"a1":"b1","sample":"b2"})
            self.assertEqual(store.pending(2),{"waiting"})
            self.assertEqual(store.approved_sources(2),{"rebuild"})
            self.assertEqual(store.reviews()[0]["id"],9)
            self.assertEqual(store.jobs()[0]["id"],7)
            self.assertEqual(client["last_check"]["counts"],{"added":1})
