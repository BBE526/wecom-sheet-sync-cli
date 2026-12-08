"""One implementation shared by the local web console and the command line."""
from __future__ import annotations

from collections import Counter
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import threading
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit

from .constants import COMPANY_TITLE, DESCRIPTION_TITLE, PRIORITY_TITLE
from .customer_creation import create_customer
from .manual_engine import sync_client
from .manual_pending import read_pending_table
from .manual_transport import CliError, ManualTransport, customer_fields
from .manual_batch import register_selected
from .manual_store import BusyError, stamp


def sheet_ref(document, url="", name="", sheet_id=""):
    query = parse_qs(urlsplit(url).query)
    explicit_id = sheet_id or (query.get("tab") or [""])[0]
    choices = [s for s in document["sheets"] if s["type"] == "smartsheet"]
    matches = [s for s in choices if (not name or s["title"] == name) and (not explicit_id or s["id"] == explicit_id)]
    if len(matches) != 1:
        names = "、".join(s["title"] for s in choices)
        raise ValueError(f"请打开要接入的数据子表后复制链接，或指定子表名称。可选子表有 {names or '（无）'}。")
    s = matches[0]
    docid = document["docid"]
    base = urlsplit(document.get("url") or f"https://doc.weixin.qq.com/smartsheet/{docid}")
    params = parse_qs(base.query)
    for key in ("scode","viewId"):
        if key in query:
            params[key] = query[key]
    params["tab"] = [s["id"]]
    return dict(docid=docid, name=document["title"], sheet_id=s["id"], sheet_title=s["title"],
                view_id=(params.get("viewId") or [""])[0],
                url=urlunsplit(("https","doc.weixin.qq.com",f"/smartsheet/{docid}",urlencode(params,doseq=True),"")))


def view_ref(ref):
    if not ref:
        return None
    return dict(title=ref["name"],sheet_name=ref["sheet_title"],
                url=ref.get("url") or f"https://doc.weixin.qq.com/smartsheet/{ref['docid']}?tab={ref['sheet_id']}")


def target_view(ref):
    if not ref:
        return None
    return dict(id=ref["docid"],docid=ref["docid"],sheet_id=ref["sheet_id"],
                **view_ref(ref),checked_at=ref.get("checked_at"))


def verified_pairs(path, source, target):
    with closing(sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)) as db:
        row = db.execute("SELECT value FROM kv WHERE key='initial_import'").fetchone()
        meta = json.loads(row[0]) if row else {}
        if (meta.get("status"),meta.get("source_document"),meta.get("source_sheet"),
            meta.get("target_document"),meta.get("target_sheet")) != (
            "verified",source["docid"],source["sheet_id"],target["docid"],target["sheet_id"]):
            raise ValueError("导入记录与当前 A/B 表不一致。")
        key = source["docid"] + "#" + source["sheet_id"]
        return db.execute("SELECT source,target FROM mappings WHERE client=? AND archived=0", (key,)).fetchall()


class PreviewReader:
    """Share the B snapshot across customers in one read-only batch."""
    def __init__(self, transport, target):
        self.transport = transport
        self.target = target
        self.cache = {}

    def __getattr__(self, name):
        return getattr(self.transport,name)

    def _read(self, name, ref, *args):
        read = getattr(self.transport,name)
        if ref != self.target:
            return read(ref,*args)
        if name not in self.cache:
            self.cache[name] = read(ref,*args)
        return self.cache[name]

    def fields(self, ref):
        return self._read("fields",ref)

    def rows(self, ref, *, fields=None):
        if fields is not None:
            return self.transport.rows(ref,fields=fields)
        return self._read("rows",ref)

    def check_company(self, ref, fields):
        return self._read("check_company",ref,fields)


class ManualApp:
    def __init__(self, store, transport_factory=ManualTransport):
        self.store = store
        self.transport_factory = transport_factory

    def configure(self, source_url, target_url, ledger=None):
        with closing(self.store.acquire()):
            if self.store.setting("target"):
                raise ValueError("工作台已经配置。")
            tr = self.transport_factory()
            a = sheet_ref(tr.inspect_document(source_url), source_url)
            b = sheet_ref(tr.inspect_document(target_url), target_url)
            tr.check_company(b, tr.fields(b))
            b["checked_at"] = stamp()
            pairs = verified_pairs(ledger,a,b) if ledger else []
            self.store.initialise(b, a, a, pairs)
            return f"已接入 {a['name']}，载入 {len(pairs)} 对记录。"

    def pin_customer_template(self, url):
        with closing(self.store.acquire()):
            tr = self.transport_factory()
            ref = sheet_ref(tr.inspect_document(url), url)
            fields = tr.fields(ref)
            customer_fields(fields)
            columns = {f["field_title"]: f for f in fields}
            if DESCRIPTION_TITLE not in columns or columns[DESCRIPTION_TITLE]["field_type"] != "text":
                raise ValueError("模板缺少需求描述文本列。")
            rows = tr.rows(ref)
            previous = self.store.setting("customer_template")
            same_sheet = previous and (previous["docid"],previous["sheet_id"]) == (ref["docid"],ref["sheet_id"])
            ids = [s["id"] for s in previous["seeds"]] if same_sheet else list(rows)
            if len(ids) != 2 or any(rid not in rows for rid in ids):
                raise ValueError("首次指定的模板须恰有两条预置行，已固定模板须保留这两行。")
            seeds = [dict(id=rid,description=tr.signature(columns[DESCRIPTION_TITLE], rows[rid].get(DESCRIPTION_TITLE)),
                          priority=tr.signature(columns[PRIORITY_TITLE], rows[rid].get(PRIORITY_TITLE))) for rid in ids]
            if any(not s["description"] or not s["priority"] for s in seeds):
                raise ValueError("两条预置行都需要填写描述和程度。")
            self.store.set_customer_template(ref,seeds)
            return f"客户模板已固定为「{ref['name']} · {ref['sheet_title']}」，两条预置行将排除同步。"

    def state(self):
        with self.store.read_snapshot():
            target = self.store.setting("target")
            clients = [dict(id=c["id"],docid=c["a"]["docid"],sheet_id=c["a"]["sheet_id"],
                            **view_ref(c["a"]),enabled=c["enabled"],target_id=c["b"]["docid"],
                            mapped_count=c["mapped_count"],last_run=c["last_run"],last_check=c["last_check"])
                       for c in self.store.all_clients()]
            ignored = self.store.ignored_documents()
            return dict(app="wecom-manual",target=target_view(target),
                        targets=[target_view(t) for t in self.store.targets()],
                        template=view_ref(self.store.setting("template")),
                        template_seed_count=len((self.store.setting("customer_template") or {}).get("seeds",[])),
                        clients=[c for c in clients if target and c["target_id"] == target["docid"]],
                        all_clients=clients, ignored_documents=ignored,
                        ignored_docids=[d["docid"] for d in ignored],catalog=self.store.catalog_documents(),
                        jobs=self.store.jobs(),reviews=self.store.reviews(),
                        ignored_reviews=self.store.ignored_reviews())

    def set_review_ignored(self, entry_id, body, *, ignored):
        cid, source = body.get("client_id"), body.get("source")
        if type(cid) is not int or cid < 1 or not isinstance(source,str) or not source.strip():
            raise ValueError("请选择带有客户和 A 行编号的记录。")
        with closing(self.store.acquire()):
            self.expect_target(body,required=True)
            if ignored:
                self.store.ignore_review(entry_id,cid,source,body.get("code"))
            else:
                self.store.restore_ignored_review(entry_id,cid,source)
        return {"ok":True}

    def pending_table(self, body):
        cid = body.get("client_id")
        if type(cid) is not int or cid < 1 or cid > 2**63-1:
            raise ValueError("请选择当前 B 总表下已关联的客户 A 表。")

        def selection():
            self.expect_target(body,required=True)
            client = self.store.client(cid)
            if not client:
                raise ValueError("这张 A 表未关联当前 B 总表，请刷新选择。")
            excluded = self.store.excluded_sources(client,{},remember=False) | self.store.ignored_review_sources(cid)
            return client, excluded, self.store.setting("customer_template")

        with self.store.read_snapshot():
            client, excluded, template = selection()
            seed_matcher = self.store.template_matcher()
        buckets = read_pending_table(self.transport_factory(),client,excluded,seed_matcher)
        with self.store.read_snapshot():
            latest, current_excluded, current_template = selection()
            if (latest["a"] != client["a"] or latest["target_id"] != client["target_id"]
                    or current_excluded != excluded or current_template != template):
                raise BusyError("读取期间，表格关联或忽略规则已变化，请重新读取。")
        return dict(client_id=cid,target_id=client["target_id"],buckets=buckets,checked_at=stamp())

    def expect_target(self, body, *, required=False, kind=None):
        """Validate the workspace visible when the operator chose an action."""
        legacy_bind = kind == "resolve" and body.get("action") == "bind" and "candidate_id" not in body
        if "expected_target_id" in body:
            expected = body["expected_target_id"]
        elif "target_id" in body and not legacy_bind:
            expected = body["target_id"]
        elif required and len(self.store.targets()) > 1:
            raise BusyError("请刷新工作台，确认当前 B 总表后重新操作。")
        else:
            return
        actual = self.store.setting("target")
        if (expected or None) != (actual["docid"] if actual else None):
            raise BusyError("当前 B 总表已切换，请刷新后重新选择。")

    def add_target(self, jid, body, tr):
        url = str(body.get("url") or "").strip()
        if not url:
            raise ValueError("请输入 B 总表的数据子表链接。")
        self.store.progress(jid,"running","正在核对 B 总表、企业名称列和选定视图")
        ref = sheet_ref(tr.inspect_document(url),url,str(body.get("sheet_name") or "").strip())
        fields = tr.fields(ref)
        tr.check_company(ref,fields)
        if not fields or fields[0]["field_title"] != COMPANY_TITLE or fields[0]["field_type"] != "text":
            raise ValueError("B 总表第一列须为文本类型的「企业名称」。")
        ref["checked_at"] = stamp()
        self.store.add_target(ref,job_id=jid)
        self.store.progress(jid,"done",f"已关联 B 总表「{ref['name']} · {ref['sheet_title']}」。")

    def search(self, body):
        self.expect_target(body)
        query = body.get("query", "")
        cursor = body.get("cursor")
        if not isinstance(query,str) or len(query) > 256:
            raise ValueError("请输入 256 字以内的表名关键词。")
        if cursor is not None and (not isinstance(cursor,str) or not cursor or len(cursor) > 4096):
            raise ValueError("翻页参数无效，请重新搜索。")
        query = query.strip()
        try:
            page = self.transport_factory().search_documents(query,cursor)
        except CliError as exc:
            if cursor:
                raise
            page = dict(items=[],next_cursor=None,notice=f"企微搜索未完成，当前显示本机已知的表。{exc}")
        remote = page["items"]
        self.store.remember_documents(remote)
        with self.store.read_snapshot():
            self.expect_target(body)
            local = {d["docid"]:{**d,"status":"available"} for d in self.store.catalog_documents()}
            local.update({docid:dict(docid=docid,title=d["name"],url=d["url"],status="available")
                          for docid,d in self.store.detached_refs().items()})
            local.update({d["docid"]:{**d,"status":"ignored"} for d in self.store.ignored_documents()})
            current = self.store.setting("target")
            for c in self.store.all_clients():
                ref, owner = c["a"], c["b"]
                status = ("active" if c["enabled"] else "paused") if current and owner["docid"] == current["docid"] else "other"
                local[ref["docid"]] = dict(docid=ref["docid"],title=ref["name"],url=ref["url"],
                                           status=status,client_id=c["id"],target_id=owner["docid"],target_title=owner["name"])
            for b in self.store.targets():
                local[b["docid"]] = dict(docid=b["docid"],title=b["name"],url=view_ref(b)["url"],status="target")
        items = {}
        for d in remote:
            known = local.get(d["docid"],{})
            items[d["docid"]] = {"status":"available",**known,**d,"source":"wecom"}
        if not cursor:
            for docid,d in local.items():
                if docid not in items and query.casefold() in d["title"].casefold():
                    items[docid] = {**d,"source":"local"}
        return {**page,"items":list(items.values())}

    def start(self, kind, body, *, background=True, require_scope=False):
        if kind not in ("preview","sync","register","register_batch","create","resolve","add_target"):
            raise ValueError("未知操作。")
        lease = self.store.acquire()
        try:
            self.expect_target(body,required=require_scope,kind=kind)
            if not self.store.setting("target") and kind != "add_target":
                raise ValueError("请先关联 B 总表。")
            self.store.recover_jobs()
            jid = self.store.new_job(kind)
        except BaseException:
            lease.close()
            raise

        def execute():
            with closing(lease):
                try:
                    self.store.progress(jid,"running","正在连接企业微信")
                    tr = self.transport_factory()
                    if kind == "add_target":
                        self.add_target(jid,body,tr)
                    elif kind in ("preview","sync"):
                        self.sync(jid, kind, body, tr)
                    elif kind == "register_batch":
                        register_selected(self,jid,body,tr)
                    elif kind in ("register","create"):
                        self.onboard(jid, kind, body, tr)
                    else:
                        self.resolve(jid, body, tr)
                except Exception as exc:
                    self.store.progress(jid,"failed",str(exc))
        if background:
            threading.Thread(target=execute,name=f"manual-job-{jid}",daemon=True).start()
        else:
            execute()
        return jid

    def onboard(self, jid, kind, body, tr):
        if kind == "register":
            url = str(body.get("url") or "").strip()
            if not url:
                raise ValueError("请输入 A 表链接。")
            ref = sheet_ref(tr.inspect_document(url), url, str(body.get("sheet_name") or "").strip())
        else:
            title = str(body.get("title") or "").strip()
            if not title or len(title) > 128:
                raise ValueError("请输入 1 至 128 字的企业名称。")
            if (any(c["name"] == title for c in self.store.all_clients())
                    or any(d["name"] == title for d in self.store.detached_refs().values())):
                raise ValueError("同名企业已接入，请先查看表清单。")
            template = self.store.setting("template")
            policy = self.store.setting("customer_template")
            if body.get("template_client_id"):
                client = next((c for c in self.store.all_clients() if c["id"] == int(body["template_client_id"])),None)
                if not client:
                    raise ValueError("找不到选定的 A 模板。")
                chosen = client["a"]
                if policy and (chosen["docid"],chosen["sheet_id"]) != (policy["docid"],policy["sheet_id"]):
                    raise ValueError("新客户表须使用工作台指定的客户模板。")
                template = chosen
            if not template:
                raise ValueError("请先指定客户模板，或选择已接入的 A 表作为模板。")
            template = self.refresh(tr, template)
            if policy:
                return create_customer(self,jid,tr,title,template,policy)
            self.store.progress(jid,"running",f"正在按「{template['name']}」的字段创建空白 A 表")
            doc = tr.create_from_template(template["docid"],template["sheet_title"],title)
            ref = sheet_ref(doc)
        self.store.register(ref)
        self.store.progress(jid,"done",f"已接入 {ref['name']} · {ref['sheet_title']}")

    @staticmethod
    def refresh(tr, ref):
        return sheet_ref(tr.inspect_document(ref["docid"]), ref["url"], sheet_id=ref["sheet_id"])

    def select_clients(self, body):
        clients = self.store.clients()
        wanted = body.get("client_ids")
        if wanted is not None:
            if not isinstance(wanted,list) or not wanted or not all(type(x) is int for x in wanted):
                raise ValueError("请至少选择一张已启用的 A 表。")
            clients = [c for c in clients if c["id"] in wanted]
            if {c["id"] for c in clients} != set(wanted) or any(not c["enabled"] for c in clients):
                raise ValueError("选中的 A 表不存在或已暂停，请刷新表清单。")
        clients = [c for c in clients if c["enabled"]]
        if not clients:
            raise ValueError("没有已启用的 A 表。")
        return clients

    def sync(self, jid, kind, body, tr):
        clients = self.select_clients(body)
        b = self.refresh(tr,self.store.setting("target"))
        self.store.refresh_target(b)
        if kind == "preview" and len(clients) > 1:
            tr = PreviewReader(tr,b)
        titles = Counter()
        refs = {}
        errors = {}
        for i,c in enumerate(clients,1):
            self.store.progress(jid,"running",f"正在核对子表 {i}/{len(clients)} · {c['name']}")
            try:
                ref = self.refresh(tr,c["a"])
                refs[c["id"]] = ref
                titles[ref["name"]] += 1
            except Exception as exc:
                errors[c["id"]] = str(exc)
        results = []
        failures = 0
        for i,c in enumerate(clients,1):
            self.store.progress(jid,"running",f"正在处理 {i}/{len(clients)} · {c['name']}",results)
            try:
                if c["id"] in errors:
                    raise ValueError(errors[c["id"]])
                a = refs[c["id"]]
                if titles[a["name"]] > 1:
                    raise ValueError("多张 A 文档使用同一企业名称，请先核对文档名称。")
                self.store.refresh_client(c["id"],a)
                c.update(a=a,b=b,name=a["name"])
                result = sync_client(self.store,tr,c,apply=kind=="sync")
                self.store.update_reviews(c["id"],result["details"],applied=kind=="sync",counts=result["counts"])
            except Exception as exc:
                details = [dict(kind="review",source_id="",target_id="",code="read_error",message=str(exc))]
                result = dict(counts=dict(added=0,updated_a=0,updated_b=0,unchanged=0,review=1),details=details)
                self.store.update_reviews(c["id"],details,applied=False,counts=result["counts"])
            if any(d.get("code") in ("read_error","readback","write_error","schema") for d in result["details"]):
                failures += 1
            results.append(dict(client_id=c["id"],client_title=c["name"],**result))
        if any(not any(d.get("code") in ("schema","read_error") for d in r["details"]) for r in results):
            self.store.refresh_target({**b, "checked_at":stamp()})
        review_count = sum(r["counts"]["review"] for r in results)
        label = "同步" if kind == "sync" else "预览"
        self.store.progress(jid, "partial" if failures else "done",
                            f"{len(results)} 张 A 表{label}结束，{review_count} 项待处理。", results)

    def resolve(self, jid, body, tr):
        review = next((r for r in self.store.reviews() if r["id"] == body["id"]),None)
        if not review:
            raise ValueError("该项目已处理，请刷新人工队列。")
        action = body.get("action")
        if action not in ("recheck","bind","create") or action not in {a["value"] for a in review["actions"]}:
            raise ValueError("此项目不支持该操作。")
        if action == "recheck":
            self.sync(jid,"preview",dict(client_ids=[review["client_id"]]),tr)
            return
        cid = review["client_id"]
        client = self.store.client(cid)
        if not client or not client["enabled"]:
            raise ValueError("请先启用这张 A 表。")
        a,b = self.refresh(tr,client["a"]),self.refresh(tr,client["b"])
        self.store.refresh_client(cid,a)
        client.update(a=a,b=b,name=a["name"])
        fresh = sync_client(self.store,tr,client,apply=False)
        self.store.update_reviews(cid,fresh["details"],False)
        current = next((r for r in self.store.reviews() if r["id"] == review["id"]),None)
        if (not current or not any(d.get("source_id") == review["source"] and d.get("code") == review["code"]
                                   for d in fresh["details"])):
            raise ValueError("表内容已经变化，请查看最新预览再决定。")
        tid = body.get("candidate_id",body.get("target_id"))
        if action == "bind" and (tid not in {x["id"] for x in current["candidates"]} or tid in self.store.claimed_targets(b)):
            raise ValueError("这条 B 记录已变化或已配对，请刷新后重新选择。")
        self.store.decide(current,action,tid)
        self.store.progress(jid,"done","已保存决定，执行同步时将应用配对规则。")
