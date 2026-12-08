"""Transactional schema migration for the local manual workspace."""
import json


VERSION = 3
COMMON = (
    "CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
    """CREATE TABLE IF NOT EXISTS clients (id INTEGER PRIMARY KEY, docid TEXT NOT NULL UNIQUE,
       name TEXT NOT NULL UNIQUE, ref TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1,
       detached INTEGER NOT NULL DEFAULT 0, target_id TEXT NOT NULL)""",
    "CREATE TABLE IF NOT EXISTS targets (docid TEXT PRIMARY KEY, ref TEXT NOT NULL)",
    """CREATE TABLE IF NOT EXISTS document_catalog (docid TEXT PRIMARY KEY,
       title TEXT NOT NULL, url TEXT NOT NULL, ignored INTEGER NOT NULL DEFAULT 0)""",
    """CREATE TABLE IF NOT EXISTS excluded_rows (client INTEGER NOT NULL, source TEXT NOT NULL,
       PRIMARY KEY(client,source))""",
    "CREATE TABLE IF NOT EXISTS customer_sheets (client INTEGER PRIMARY KEY)",
)

# In each of these tables the old rows belong to the one original B.
SCOPED = {
    "pairs": ("client,source,target", """client INTEGER NOT NULL, source TEXT NOT NULL, target TEXT NOT NULL,
              PRIMARY KEY(target_id,client,source), UNIQUE(target_id,target)"""),
    "pending_add": ("client,source", """client INTEGER NOT NULL, source TEXT NOT NULL,
                    PRIMARY KEY(target_id,client,source)"""),
    "approvals": ("client,source,reason,evidence", """client INTEGER NOT NULL, source TEXT NOT NULL,
                 reason TEXT NOT NULL, evidence TEXT NOT NULL DEFAULT '', PRIMARY KEY(target_id,client,source)"""),
    "reviews": ("id,client,source,code,detail", """id INTEGER PRIMARY KEY, client INTEGER NOT NULL,
               source TEXT NOT NULL, code TEXT NOT NULL, detail TEXT NOT NULL, UNIQUE(target_id,client,source,code)"""),
    "checks": ("client,value", """client INTEGER NOT NULL, value TEXT, last_run TEXT,
               PRIMARY KEY(target_id,client)"""),
    "jobs": ("id,kind,status,created_at,message,results", """id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL,
             status TEXT NOT NULL, created_at TEXT NOT NULL, message TEXT NOT NULL, results TEXT NOT NULL"""),
    "customer_creations": ("title,state", "title TEXT PRIMARY KEY, state TEXT NOT NULL"),
}


def columns(db, table):
    return {row["name"] for row in db.execute(f"PRAGMA table_info({table})")}


def migrate(db):
    db.execute("BEGIN IMMEDIATE")
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version == VERSION:
        return
    if version not in (0, 1, 2):
        raise ValueError("工作台数据库版本高于当前程序。")
    if version == 0:
        _add_workspaces(db)
    if version < 2:
        _add_ignored_reviews(db)
    db.execute("""CREATE TABLE field_baselines (
               target_id TEXT NOT NULL, client INTEGER NOT NULL, source TEXT NOT NULL, target TEXT NOT NULL,
               title TEXT NOT NULL, value TEXT NOT NULL, PRIMARY KEY(target_id,client,source,target,title))""")
    db.execute(f"PRAGMA user_version={VERSION}")


def _add_ignored_reviews(db):
    db.execute("""CREATE TABLE ignored_reviews (
               id INTEGER PRIMARY KEY AUTOINCREMENT, target_id TEXT NOT NULL, client INTEGER NOT NULL,
               source TEXT NOT NULL, target TEXT NOT NULL, code TEXT NOT NULL, reason TEXT NOT NULL,
               preview TEXT NOT NULL, ignored_at TEXT NOT NULL, UNIQUE(target_id,client,source))""")
    # Older installations used random 48-bit review IDs. Keep issued IDs and start
    # new decisions above that entire range so a stale tab cannot act on a recycled ID.
    db.execute("ALTER TABLE reviews RENAME TO previous_reviews")
    db.execute("""CREATE TABLE reviews (
               id INTEGER PRIMARY KEY AUTOINCREMENT, target_id TEXT NOT NULL, client INTEGER NOT NULL,
               source TEXT NOT NULL, code TEXT NOT NULL, detail TEXT NOT NULL, UNIQUE(target_id,client,source,code))""")
    db.execute("""INSERT INTO reviews(id,target_id,client,source,code,detail)
               SELECT id,target_id,client,source,code,detail FROM previous_reviews""")
    db.execute("DROP TABLE previous_reviews")
    db.execute("UPDATE sqlite_sequence SET seq=max(seq,?) WHERE name='reviews'", (1 << 48,))


def _add_workspaces(db):
    for statement in COMMON:
        db.execute(statement)
    target = db.execute("SELECT value FROM settings WHERE key='target'").fetchone()
    original = json.loads(target[0])["docid"] if target else ""
    if target:
        db.execute("INSERT INTO targets VALUES (?,?)", (original,target[0]))
    old_clients = columns(db, "clients")
    if "detached" not in old_clients:
        db.execute("ALTER TABLE clients ADD COLUMN detached INTEGER NOT NULL DEFAULT 0")
    if "target_id" not in old_clients:
        db.execute("ALTER TABLE clients ADD COLUMN target_id TEXT NOT NULL DEFAULT ''")
        db.execute("UPDATE clients SET target_id=?", (original,))
    for table, (names, definition) in SCOPED.items():
        existing = columns(db, table)
        if existing:
            db.execute(f"ALTER TABLE {table} RENAME TO legacy_{table}")
        db.execute(f"CREATE TABLE {table} (target_id TEXT NOT NULL, {definition})")
        if existing:
            source = names
            if table == "approvals" and "evidence" not in existing:
                source = "client,source,reason,''"
            db.execute(f"INSERT INTO {table}(target_id,{names}) SELECT ?,{source} FROM legacy_{table}", (original,))
            db.execute(f"DROP TABLE legacy_{table}")
    if "last_run" in old_clients:
        db.execute("""INSERT INTO checks(target_id,client,last_run)
                   SELECT target_id,id,last_run FROM clients WHERE last_run IS NOT NULL
                   ON CONFLICT(target_id,client) DO UPDATE SET last_run=excluded.last_run""")
    db.execute("CREATE INDEX jobs_by_workspace ON jobs(target_id,id DESC)")
