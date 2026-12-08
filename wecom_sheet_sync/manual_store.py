"""Local configuration, verified row identities, operator decisions and job history."""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager, closing
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .constants import DESCRIPTION_TITLE
from .manual_schema import VERSION, migrate


IGNORABLE_REVIEW_CODES = frozenset({"historical_match", "missing_a", "missing_b", "empty_a", "empty_b"})


def stamp():
    return datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds")


def dump(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


class BusyError(ValueError):
    pass


class ManualStore:
    def __init__(self, path, *, target_id=None):
        self.path = Path(path).resolve()
        self._fixed_target_id = target_id
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._snapshot = ContextVar("manual_store_read", default=None)
        with self.db() as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version < VERSION:
                with closing(self.acquire()):
                    migrate(db)
                    db.commit()
            elif version != VERSION:
                raise ValueError("工作台数据库版本高于当前程序。")

    @contextmanager
    def db(self):
        reader = self._snapshot.get()
        if reader is not None:
            yield reader
            return
        with closing(sqlite3.connect(self.path, timeout=10)) as db:
            db.row_factory = sqlite3.Row
            with db:
                yield db

    @contextmanager
    def read_snapshot(self):
        if self._snapshot.get() is not None:
            yield
            return
        with self.db() as db:
            db.execute("PRAGMA query_only=ON")
            db.execute("BEGIN")
            token = self._snapshot.set(db)
            try:
                yield
            finally:
                self._snapshot.reset(token)

    def acquire(self):
        # A separate SQLite write lock spans a whole job, including remote round trips.
        # It also works between the desktop server and a separately launched script.
        lease = sqlite3.connect(str(self.path) + ".lock.sqlite3", timeout=0, check_same_thread=False)
        try:
            lease.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as exc:
            lease.close()
            if getattr(exc, "sqlite_errorcode", None) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                raise BusyError("另一个任务正在运行，请在运行记录里查看进度。") from None
            raise
        return lease

    def setting(self, key):
        with self.db() as db:
            if key == "target" and self._fixed_target_id is not None:
                row = db.execute("SELECT ref FROM targets WHERE docid=?", (self._fixed_target_id,)).fetchone()
            else:
                row = db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else None

    def _active(self, db):
        if self._fixed_target_id is not None:
            return self._fixed_target_id
        row = db.execute("SELECT value FROM settings WHERE key='target'").fetchone()
        return json.loads(row[0])["docid"] if row else ""

    def _client_target(self, db, cid):
        active = self._active(db)
        if not db.execute("SELECT 1 FROM clients WHERE id=? AND target_id=? AND detached=0",
                          (cid, active)).fetchone():
            raise ValueError("这张 A 表未关联到当前 B 总表，请刷新后重试。")
        return active

    def targets(self):
        with self.db() as db:
            return [json.loads(row[0]) for row in db.execute("SELECT ref FROM targets ORDER BY rowid")]

    def add_target(self, ref, job_id=None):
        docid = ref["docid"]
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            template = db.execute("SELECT value FROM settings WHERE key='template'").fetchone()
            if (template and json.loads(template[0])["docid"] == docid
                    or db.execute("SELECT 1 FROM clients WHERE docid=?", (docid,)).fetchone()):
                raise ValueError("客户表或当前模板不能作为 B 总表。")
            if any(json.loads(r[0]).get("docid") == docid for r in db.execute("SELECT state FROM customer_creations")):
                raise ValueError("该文档正在初始化为客户 A 表。")
            known = db.execute("SELECT ref FROM targets WHERE docid=?", (docid,)).fetchone()
            if known:
                saved = json.loads(known[0])
                if saved.get("sheet_id") != ref.get("sheet_id"):
                    raise ValueError("该 B 文档已关联其他数据子表，请打开已登记的子表。")
                ref = {**saved, **ref}
            db.execute("""INSERT INTO targets VALUES (?,?) ON CONFLICT(docid)
                       DO UPDATE SET ref=excluded.ref""", (docid,dump(ref)))
            db.execute("UPDATE document_catalog SET ignored=0 WHERE docid=?", (docid,))
            self._save(db,"target",ref)
            if job_id is not None:
                db.execute("UPDATE jobs SET target_id=? WHERE id=?", (docid,job_id))

    def select_target(self, docid):
        with self.db() as db:
            row = db.execute("SELECT ref FROM targets WHERE docid=?", (docid,)).fetchone()
            if not row:
                raise ValueError("未找到已接入的 B 总表。")
            self._save(db, "target", json.loads(row[0]))

    def refresh_target(self, ref):
        with self.db() as db:
            known = db.execute("SELECT ref FROM targets WHERE docid=?", (ref["docid"],)).fetchone()
            saved = json.loads(known[0]) if known else {}
            if not known or saved.get("sheet_id") != ref.get("sheet_id") or self._active(db) != ref["docid"]:
                raise ValueError("当前总表已经变化，请刷新后重试。")
            ref = {**saved, **ref}
            db.execute("UPDATE targets SET ref=? WHERE docid=?", (dump(ref),ref["docid"]))
            self._save(db, "target", ref)

    def move_clients(self, ids, dest_docid, expected_target_id):
        if not isinstance(ids,list) or not ids or any(type(cid) is not int for cid in ids):
            raise ValueError("请选择要更换总表的客户。")
        ids = list(dict.fromkeys(ids))
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            active = self._active(db)
            if expected_target_id != active:
                raise ValueError("当前 B 总表已经变化，请刷新后重试。")
            if not db.execute("SELECT 1 FROM targets WHERE docid=?", (dest_docid,)).fetchone():
                raise ValueError("未找到目标 B 总表。")
            for cid in ids:
                changed = db.execute("UPDATE clients SET target_id=? WHERE id=? AND target_id=? AND detached=0",
                                     (dest_docid,cid,active)).rowcount
                if not changed:
                    raise ValueError("所选 A 表的关联已变化，请刷新后重试。")
        return len(ids)

    def set_customer_template(self, ref, seeds):
        if len(seeds) != 2 or len({s["id"] for s in seeds}) != 2 or len({s["description"] for s in seeds}) != 2:
            raise ValueError("模板需要两条可区分的预置记录。")
        if not self.setting("target") or any(t["docid"] == ref["docid"] for t in self.targets()):
            raise ValueError("请使用独立于 B 总表的已授权模板。")
        policy = dict(docid=ref["docid"],sheet_id=ref["sheet_id"],seeds=seeds)
        with self.db() as db:
            self._save(db,"template",ref)
            self._save(db,"customer_template",policy)
            row = db.execute("SELECT id,ref FROM clients WHERE docid=?",(ref["docid"],)).fetchone()
            if row and json.loads(row["ref"])["sheet_id"] == ref["sheet_id"]:
                db.executemany("INSERT OR IGNORE INTO excluded_rows VALUES (?,?)",((row["id"],s["id"]) for s in seeds))

    @staticmethod
    def description(row):
        raw = row.get(DESCRIPTION_TITLE)
        if isinstance(raw,str):
            return raw
        if isinstance(raw,list) and all(isinstance(i,dict) and isinstance(i.get("text"),str) for i in raw):
            return "".join(i["text"] for i in raw)
        return ""

    def template_matcher(self):
        policy = self.setting("customer_template") or {}
        descriptions = {s["description"] for s in policy.get("seeds",[])}
        return lambda row: self.description(row) in descriptions

    def excluded_sources(self, client, rows, *, remember=True):
        policy = self.setting("customer_template")
        cid = client["id"]
        marked = set()
        if policy:
            ref = client["a"]
            if (ref["docid"],ref["sheet_id"]) == (policy["docid"],policy["sheet_id"]):
                marked.update(s["id"] for s in policy["seeds"])
            descriptions = {s["description"] for s in policy["seeds"]}
            marked.update(rid for rid,row in rows.items() if self.description(row) in descriptions)
        with self.db() as db:
            previous = {r[0] for r in db.execute("SELECT source FROM excluded_rows WHERE client=?",(cid,))}
            if remember and marked - previous:
                db.executemany("INSERT OR IGNORE INTO excluded_rows VALUES (?,?)",((cid,rid) for rid in marked - previous))
        return marked | previous

    def customer_creation(self, title):
        with self.db() as db:
            row = db.execute("SELECT state,target_id FROM customer_creations WHERE title=?",(title,)).fetchone()
            if row and row["target_id"] != self._active(db):
                raise ValueError("该企业的建表任务尚未完成，请切回原 B 总表继续。")
            return json.loads(row["state"]) if row else None

    def save_customer_creation(self, title, state):
        with self.db() as db:
            target = self._active(db)
            pending = db.execute("SELECT target_id FROM customer_creations WHERE title=?", (title,)).fetchone()
            if pending and pending[0] != target:
                raise ValueError("该企业的建表任务属于另一张 B 总表。")
            if state is None:
                db.execute("DELETE FROM customer_creations WHERE title=? AND target_id=?",(title,target))
            else:
                db.execute("INSERT OR REPLACE INTO customer_creations(target_id,title,state) VALUES (?,?,?)",
                           (target,title,dump(state)))

    def complete_customer_creation(self, title, ref, seed_ids):
        if title != ref["name"] or len(seed_ids) != 2 or len(set(seed_ids)) != 2 or not all(seed_ids):
            raise ValueError("新客户表的文档名称或预置行未通过校验。")
        with self.db() as db:
            pending = db.execute("SELECT target_id FROM customer_creations WHERE title=?", (title,)).fetchone()
            if pending and pending[0] != self._active(db):
                raise ValueError("请切回创建该客户表时使用的 B 总表。")
            cid = self._insert(db, ref)
            db.execute("INSERT INTO customer_sheets VALUES (?)",(cid,))
            db.executemany("INSERT INTO excluded_rows VALUES (?,?)",((cid,rid) for rid in seed_ids))
            db.execute("DELETE FROM customer_creations WHERE title=?",(title,))
            db.execute("UPDATE document_catalog SET ignored=0 WHERE docid=?",(ref["docid"],))
        return cid

    @staticmethod
    def _save(db, key, value):
        db.execute("INSERT OR REPLACE INTO settings VALUES (?,?)", (key, dump(value)))

    def initialise(self, target, template, source=None, pairs=()):
        if target["docid"] == template["docid"] or source and source["docid"] == target["docid"]:
            raise ValueError("A 表与 B 总表需要使用不同的文档。")
        with self.db() as db:
            if db.execute("SELECT 1 FROM settings LIMIT 1").fetchone():
                raise ValueError("工作台已经配置。为保护已有配对，请使用当前总表。")
            self._save(db, "target", target)
            db.execute("INSERT INTO targets VALUES (?,?)", (target["docid"],dump(target)))
            self._save(db, "template", template)
            if source:
                cid = self._insert(db, source)
                db.executemany("INSERT INTO pairs(target_id,client,source,target) VALUES (?,?,?,?)",
                               ((target["docid"],cid,a,b) for a,b in pairs))

    def _insert(self, db, ref):
        target = self._active(db)
        if not target or db.execute("SELECT 1 FROM targets WHERE docid=?", (ref["docid"],)).fetchone():
            raise ValueError("请选择独立于 B 总表的客户文档。")
        try:
            return db.execute("INSERT INTO clients(docid,name,ref,target_id) VALUES (?,?,?,?)",
                              (ref["docid"], ref["name"], dump(ref),target)).lastrowid
        except sqlite3.IntegrityError:
            raise ValueError("该文档或同名企业已接入，请在表清单中核对。") from None

    def register(self, ref):
        with self.db() as db:
            target_id = self._active(db)
            if not target_id or db.execute("SELECT 1 FROM targets WHERE docid=?", (ref["docid"],)).fetchone():
                raise ValueError("请先配置独立的 B 总表。")
            pending = db.execute("SELECT title,state FROM customer_creations").fetchall()
            if any(r["title"] == ref["name"] or json.loads(r["state"]).get("docid") == ref["docid"] for r in pending):
                raise ValueError("该客户表仍在初始化。请在「按模板建表」中输入原企业名称，继续完成建表。")
            saved = db.execute("SELECT id,ref FROM clients WHERE docid=? AND detached=1",(ref["docid"],)).fetchone()
            if saved:
                original = json.loads(saved["ref"])
                if original["sheet_id"] != ref["sheet_id"]:
                    raise ValueError(f"请接回原数据子表「{original['sheet_title']}」，以保留既有行配对。")
                cid = saved["id"]
                try:
                    db.execute("UPDATE clients SET detached=0,enabled=1,name=?,ref=?,target_id=? WHERE id=?",
                               (ref["name"],dump(ref),target_id,cid))
                except sqlite3.IntegrityError:
                    raise ValueError("已有另一张同名企业表，请先区分文档名称。") from None
            else:
                cid = self._insert(db, ref)
            db.execute("UPDATE document_catalog SET ignored=0 WHERE docid=?", (ref["docid"],))
            return cid

    def detached_refs(self):
        with self.db() as db:
            return {r["docid"]:json.loads(r["ref"]) for r in db.execute("SELECT docid,ref FROM clients WHERE detached=1")}

    def remember_documents(self, docs):
        with self.db() as db:
            db.executemany("""INSERT INTO document_catalog(docid,title,url) VALUES (?,?,?)
                              ON CONFLICT(docid) DO UPDATE SET title=excluded.title,url=excluded.url""",
                           ((d["docid"],d["title"],d["url"]) for d in docs))

    def catalog_documents(self):
        with self.db() as db:
            return [dict(r) for r in db.execute("SELECT docid,title,url FROM document_catalog ORDER BY title,docid")]

    def ignored_documents(self):
        with self.db() as db:
            return [dict(r) for r in db.execute("SELECT docid,title,url FROM document_catalog WHERE ignored=1 ORDER BY title,docid")]

    def ignored_docids(self):
        with self.db() as db:
            return {r[0] for r in db.execute("SELECT docid FROM document_catalog WHERE ignored=1")}

    def set_ignored(self, docid, ignored, expected_status=None):
        self.set_ignored_many([dict(docid=docid, expected_status=expected_status)], ignored)

    def set_ignored_many(self, selections, ignored):
        if (not isinstance(ignored,bool) or not isinstance(selections,list)
                or not 1 <= len(selections) <= 100):
            raise ValueError("每次请选择 1 至 100 张智能表。")
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            active = self._active(db)
            for item in selections:
                if not isinstance(item,dict) or not isinstance(item.get("docid"),str) or not item["docid"]:
                    raise ValueError("请选择智能表和接入状态。")
                self._set_preference(db,item["docid"],ignored,item.get("expected_status"),active)
        return len(selections)

    @staticmethod
    def _set_preference(db, docid, ignored, expected, active):
        if db.execute("SELECT 1 FROM targets WHERE docid=?", (docid,)).fetchone():
            raise ValueError("该文档已接入为 B 总表。")
        current = db.execute("SELECT id,ref,enabled,target_id FROM clients WHERE docid=? AND detached=0",
                             (docid,)).fetchone()
        catalog = db.execute("SELECT ignored FROM document_catalog WHERE docid=?",(docid,)).fetchone()
        status = "ignored" if catalog and catalog[0] else "available"
        if current:
            if current["target_id"] != active:
                raise ValueError("该 A 表关联了其他总表，请在对应工作区操作。")
            status = "active" if current["enabled"] else "paused"
        if expected is not None and expected != status:
            raise ValueError("这张表的接入状态已经变化，请刷新清单后再操作。")
        if current:
            if not ignored:
                raise ValueError("这张 A 表已接入。")
            ref = json.loads(current["ref"])
            db.execute("""INSERT INTO document_catalog(docid,title,url) VALUES (?,?,?)
                          ON CONFLICT(docid) DO NOTHING""", (docid,ref["name"],ref["url"]))
            db.execute("UPDATE clients SET enabled=0,detached=1 WHERE id=?", (current["id"],))
        if not db.execute("UPDATE document_catalog SET ignored=? WHERE docid=?", (ignored,docid)).rowcount:
            raise ValueError("请先搜索这张智能表，再设置是否接入。")

    def clients(self):
        return self._clients(current_only=True)

    def all_clients(self):
        return self._clients(current_only=False)

    def _clients(self, *, current_only, cid=None):
        with self.db() as db:
            sql = """SELECT c.id,c.name,c.enabled,c.ref,c.target_id,t.ref AS target_ref,
                     x.value AS last_check,x.last_run,
                     EXISTS(SELECT 1 FROM customer_sheets s WHERE s.client=c.id) AS customer_defaults,
                     (SELECT COUNT(*) FROM pairs p WHERE p.client=c.id AND p.target_id=c.target_id AND NOT EXISTS
                      (SELECT 1 FROM excluded_rows e WHERE e.client=p.client AND e.source=p.source)) AS mapped_count
                     FROM clients c JOIN targets t ON t.docid=c.target_id
                     LEFT JOIN checks x ON x.client=c.id AND x.target_id=c.target_id WHERE c.detached=0"""
            params = []
            if current_only:
                sql += " AND c.target_id=?"
                params.append(self._active(db))
            if cid is not None:
                sql += " AND c.id=?"
                params.append(cid)
            rows = db.execute(sql+" ORDER BY c.id",params).fetchall()
        return [dict(id=r["id"], name=r["name"], a=json.loads(r["ref"]), b=json.loads(r["target_ref"]),
                     target_id=r["target_id"], enabled=bool(r["enabled"]), customer_defaults=bool(r["customer_defaults"]),
                     mapped_count=r["mapped_count"], last_run=r["last_run"],
                     last_check=json.loads(r["last_check"]) if r["last_check"] else None) for r in rows]

    def client(self, cid):
        return next(iter(self._clients(current_only=True,cid=cid)),None) if type(cid) is int else None

    def refresh_client(self, cid, ref):
        with self.db() as db:
            self._client_target(db,cid)
            try:
                db.execute("UPDATE clients SET name=?,ref=? WHERE id=? AND docid=?",
                           (ref["name"], dump(ref), cid, ref["docid"]))
            except sqlite3.IntegrityError:
                raise ValueError("文档改名后与另一家已接入企业重名，请先区分文档名称。") from None
            template = db.execute("SELECT value FROM settings WHERE key='template'").fetchone()
            if template and json.loads(template[0])["docid"] == ref["docid"] and json.loads(template[0])["sheet_id"] == ref["sheet_id"]:
                self._save(db, "template", ref)

    def set_enabled(self, cid, value):
        if not isinstance(value, bool):
            raise ValueError("请选择启用或暂停。")
        with self.db() as db:
            if not db.execute("UPDATE clients SET enabled=? WHERE id=? AND detached=0 AND target_id=?",
                              (value,cid,self._active(db))).rowcount:
                raise ValueError("找不到这张 A 表。")

    def bindings(self, client_id):
        with self.db() as db:
            return dict(db.execute("SELECT source,target FROM pairs WHERE client=? AND target_id=?",
                                   (client_id,self._active(db))).fetchall())

    def field_baselines(self, cid):
        with self.db() as db:
            rows = db.execute("""SELECT source,target,title,value FROM field_baselines
                                 WHERE target_id=? AND client=?""", (self._client_target(db,cid),cid))
            return {(r["source"],r["target"],r["title"]):json.loads(r["value"]) for r in rows}

    def save_field_baselines(self, cid, values):
        if not values:
            return
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            workspace = self._client_target(db,cid)
            saved = db.executemany("""INSERT INTO field_baselines(target_id,client,source,target,title,value)
                    SELECT target_id,client,source,target,?,? FROM pairs
                    WHERE target_id=? AND client=? AND source=? AND target=?
                    ON CONFLICT(target_id,client,source,target,title) DO UPDATE SET value=excluded.value""",
                    ((title,dump(value),workspace,cid,source,target)
                     for (source,target,title),value in values.items()))
            if saved.rowcount != len(values):
                raise ValueError("行配对已变化，请重新预览后再同步。")

    def claimed_targets(self, b_ref):
        with self.db() as db:
            known = db.execute("SELECT ref FROM targets WHERE docid=?", (b_ref["docid"],)).fetchone()
            if not known or json.loads(known[0]).get("sheet_id") != b_ref.get("sheet_id"):
                raise ValueError("B 总表与配对库不一致。")
            return {r[0] for r in db.execute("SELECT target FROM pairs WHERE target_id=?", (b_ref["docid"],))}

    def pending(self, client_id):
        with self.db() as db:
            return {r[0] for r in db.execute("SELECT source FROM pending_add WHERE client=? AND target_id=?",
                                             (client_id,self._client_target(db,client_id)))}

    def begin_add(self, client_id, source_id):
        with self.db() as db:
            db.execute("INSERT INTO pending_add(target_id,client,source) VALUES (?,?,?)",
                       (self._client_target(db,client_id),client_id,source_id))

    def cancel_add(self, client_id, source_id):
        with self.db() as db:
            db.execute("DELETE FROM pending_add WHERE client=? AND source=? AND target_id=?",
                       (client_id,source_id,self._client_target(db,client_id)))

    def finish_add(self, client_id, source_id, target_id):
        with self.db() as db:
            self._bind(db,self._client_target(db,client_id),client_id,source_id,target_id)

    @staticmethod
    def _bind(db, workspace, cid, source, target):
        db.execute("""INSERT INTO pairs(target_id,client,source,target) VALUES (?,?,?,?)
                      ON CONFLICT(target_id,client,source) DO UPDATE SET target=excluded.target""",
                   (workspace,cid,source,target))
        db.execute("""DELETE FROM field_baselines WHERE target_id=? AND client=? AND source=? AND target<>?""",
                   (workspace,cid,source,target))
        db.execute("DELETE FROM pending_add WHERE target_id=? AND client=? AND source=?", (workspace,cid,source))
        db.execute("DELETE FROM approvals WHERE target_id=? AND client=? AND source=?", (workspace,cid,source))

    def allow_new(self, client_id, source_id, code, evidence):
        with self.db() as db:
            key = (self._client_target(db,client_id),client_id,source_id)
            row = db.execute("SELECT reason,evidence FROM approvals WHERE target_id=? AND client=? AND source=?",
                             key).fetchone()
            if not row:
                return False
            if evidence and tuple(row) == (code,evidence):
                return True
            db.execute("DELETE FROM approvals WHERE target_id=? AND client=? AND source=?",key)
            return False

    def approved_sources(self, client_id):
        with self.db() as db:
            return {r[0] for r in db.execute("SELECT source FROM approvals WHERE client=? AND target_id=?",
                                             (client_id,self._client_target(db,client_id)))}

    def new_job(self, kind):
        with self.db() as db:
            return db.execute("""INSERT INTO jobs(target_id,kind,status,created_at,message,results)
                              VALUES (?,?,'queued',?,'等待执行','[]')""", (self._active(db),kind,stamp())).lastrowid

    def assign_job_target(self, jid, target_docid):
        with self.db() as db:
            if not db.execute("SELECT 1 FROM targets WHERE docid=?", (target_docid,)).fetchone():
                raise ValueError("未找到目标总表。")
            db.execute("UPDATE jobs SET target_id=? WHERE id=?", (target_docid,jid))

    def recover_jobs(self):
        with self.db() as db:
            db.execute("""UPDATE jobs SET status='failed', message='上次进程中断，请先预览并核对已提交的操作。'
                          WHERE status IN ('running','queued')""")

    def progress(self, job_id, status, message, results=None):
        with self.db() as db:
            db.execute("UPDATE jobs SET status=?,message=?,results=coalesce(?,results) WHERE id=?",
                       (status,message,dump(results) if results is not None else None,job_id))

    def jobs(self):
        with self.db() as db:
            rows = db.execute("SELECT * FROM jobs WHERE target_id=? ORDER BY id DESC LIMIT 25",
                              (self._active(db),)).fetchall()
        return [{**dict(r), "results":json.loads(r["results"])} for r in rows]

    def clear_jobs(self, expected_target_id=None):
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            workspace = self._active(db)
            if expected_target_id is not None and expected_target_id != workspace:
                raise ValueError("当前 B 总表已切换，请刷新运行记录后再清空。")
            return db.execute("DELETE FROM jobs WHERE target_id=? AND status NOT IN ('running','queued')",
                              (workspace,)).rowcount

    def clear_reviews(self):
        with self.db() as db:
            workspace = self._active(db)
            return db.execute("""DELETE FROM reviews WHERE target_id=?
                              AND client IN (SELECT id FROM clients WHERE detached=0 AND target_id=?)""",
                              (workspace,workspace)).rowcount

    def ignored_review_sources(self, cid):
        with self.db() as db:
            return {row[0] for row in db.execute(
                "SELECT source FROM ignored_reviews WHERE target_id=? AND client=?",
                (self._client_target(db,cid),cid))}

    def ignored_reviews(self):
        with self.db() as db:
            return [dict(row) for row in db.execute(
                """SELECT i.id,i.client AS client_id,c.name AS client_title,i.source,i.target,
                          i.code,i.reason,i.preview,i.ignored_at
                   FROM ignored_reviews i JOIN clients c ON c.id=i.client AND c.target_id=i.target_id
                   WHERE c.detached=0 AND i.target_id=? ORDER BY i.id DESC""", (self._active(db),))]

    def ignore_review(self, review_id, client_id, source, code):
        if type(review_id) is not int:
            raise ValueError("请选择要忽略的人工项目。")
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            ws = self._client_target(db,client_id)
            rows = self._review_rows(db, ws, review_id)
            if not rows or (rows[0]["client"],rows[0]["source"],rows[0]["code"]) != (client_id,source,code):
                raise ValueError("该人工项目已变化，请刷新后重试。")
            row = rows[0]
            if not self._can_ignore(row):
                raise ValueError("此问题仍需核对，无法忽略。")
            detail = json.loads(row["detail"])
            key = (ws,client_id,source)
            db.execute("""INSERT INTO ignored_reviews(target_id,client,source,target,code,reason,preview,ignored_at)
                          VALUES (?,?,?,?,?,?,?,?)""",
                       (*key,detail.get("target_id") or row["paired_target"] or "",code,detail["message"],
                        detail.get("source_label") or detail.get("target_label") or "",stamp()))
            db.execute("DELETE FROM reviews WHERE target_id=? AND client=? AND source=?",key)

    def restore_ignored_review(self, ignore_id, client_id, source):
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            ws = self._client_target(db,client_id)
            deleted = db.execute("DELETE FROM ignored_reviews WHERE id=? AND target_id=? AND client=? AND source=?",
                                 (ignore_id,ws,client_id,source)).rowcount
            if not deleted:
                raise ValueError("该忽略规则已变化，请刷新后重试。")

    def update_reviews(self, cid, details, applied, counts=None):
        items = [d for d in details if d["kind"] == "review"]
        incomplete = any(not item.get("source_id") or item.get("code") in ("read_error","write_error","readback") for item in items)
        with self.db() as db:
            ws = self._client_target(db,cid)
            ignored = {r[0] for r in db.execute("SELECT source FROM ignored_reviews WHERE target_id=? AND client=?",(ws,cid))}
            remaining = set()
            db.executemany("DELETE FROM approvals WHERE target_id=? AND client=? AND source=? AND reason='missing_b'",
                           ((ws,cid,d["source_id"]) for d in details if d["kind"] in ("unchanged","update_a","update_b")))
            for d in items:
                key = (d.get("source_id") or "", d["code"])
                if key[0] in ignored and key[1] in IGNORABLE_REVIEW_CODES:
                    continue
                remaining.add(key)
                prev = db.execute("SELECT detail FROM reviews WHERE target_id=? AND client=? AND source=? AND code=?", (ws,cid,*key)).fetchone()
                if prev and json.loads(prev[0]).get("evidence") != d.get("evidence"):
                    db.execute("DELETE FROM reviews WHERE target_id=? AND client=? AND source=? AND code=?", (ws,cid,*key))
                db.execute("""INSERT INTO reviews(target_id,client,source,code,detail) VALUES (?,?,?,?,?)
                              ON CONFLICT(target_id,client,source,code) DO UPDATE SET detail=excluded.detail""",
                           (ws,cid,*key,dump(d)))
            for r in db.execute("SELECT source,code FROM reviews WHERE target_id=? AND client=?", (ws,cid)).fetchall():
                if tuple(r) not in remaining and (not incomplete or not r["source"]):
                    db.execute("DELETE FROM reviews WHERE target_id=? AND client=? AND source=? AND code=?", (ws,cid,*r))
            if applied:
                db.execute("""INSERT INTO checks(target_id,client,last_run) VALUES (?,?,?)
                           ON CONFLICT(target_id,client) DO UPDATE SET last_run=excluded.last_run""", (ws,cid,stamp()))
            if counts is not None:
                check = dict(kind="sync" if applied else "preview", created_at=stamp(), counts=counts)
                db.execute("""INSERT INTO checks(target_id,client,value) VALUES (?,?,?)
                           ON CONFLICT(target_id,client) DO UPDATE SET value=excluded.value""", (ws,cid,dump(check)))

    @staticmethod
    def _review_rows(db, ws, review_id=None):
        sql = """SELECT r.*,c.name,p.target AS paired_target,
                        EXISTS (SELECT 1 FROM pending_add a WHERE a.target_id=r.target_id
                                AND a.client=r.client AND a.source=r.source) AS pending
                 FROM reviews r JOIN clients c ON c.id=r.client AND c.target_id=r.target_id
                 LEFT JOIN pairs p ON p.target_id=r.target_id AND p.client=r.client AND p.source=r.source
                 WHERE c.detached=0 AND r.target_id=?"""
        if review_id is not None:
            return db.execute(sql+" AND r.id=?", (ws,review_id)).fetchall()
        return db.execute(sql+" ORDER BY r.client,r.id", (ws,)).fetchall()

    @staticmethod
    def _can_ignore(row):
        return bool(row["source"] and row["code"] in IGNORABLE_REVIEW_CODES and not row["pending"])

    def reviews(self):
        with self.db() as db:
            rows = self._review_rows(db,self._active(db))
        items = []
        for r in rows:
            detail = json.loads(r["detail"])
            ids = detail.get("candidates") or []
            actions = []
            if ids and r["code"] in ("historical_match","uncertain_add","missing_b"):
                actions.append(dict(value="bind",label="关联所选 B 行"))
            if r["code"] in ("historical_match","missing_b"):
                actions.append(dict(value="create",label="批准下次新建 B 行"))
            if self._can_ignore(r):
                actions.append(dict(value="ignore",label="以后忽略此条"))
            actions.append(dict(value="recheck",label="重新预览"))
            items.append(dict(id=r["id"],client_id=r["client"],client_title=r["name"],source=r["source"],
                              reason=detail["message"],code=r["code"],actions=actions,
                              conflicts=detail.get("conflicts",[]),
                              target=detail.get("target_id") or r["paired_target"] or "",
                              preview=detail.get("source_label") or detail.get("target_label") or "",
                              candidates=[dict(id=i,label=(detail.get("candidate_labels") or {}).get(i,i)) for i in ids]))
        return items

    def decide(self, review, action, target_id):
        if action not in ("bind","create"):
            raise ValueError("请选择关联现有 B 行或批准新建。")
        cid, source = review["client_id"], review["source"]
        with self.db() as db:
            ws = self._client_target(db,cid)
            row = db.execute("SELECT detail FROM reviews WHERE id=? AND target_id=? AND client=? AND source=?",
                             (review["id"],ws,cid,source)).fetchone()
            if not row:
                raise ValueError("该人工项目已变化，请刷新后重试。")
            if action == "bind":
                self._bind(db,ws,cid,source,target_id)
            if action == "create":
                evidence = json.loads(row[0]).get("evidence")
                if not evidence:
                    raise ValueError("配对依据已变化，请重新预览。")
                db.execute("INSERT OR REPLACE INTO approvals(target_id,client,source,reason,evidence) VALUES (?,?,?,?,?)",
                           (ws,cid,source,review["code"],evidence))
            db.execute("DELETE FROM reviews WHERE id=?", (review["id"],))
