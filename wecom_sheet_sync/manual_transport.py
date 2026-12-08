"""WeCom CLI adapter for the local, user-triggered synchronization console."""

from __future__ import annotations

import copy
import hashlib
import io
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path
from urllib.error import URLError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .constants import CREATOR_TITLE, FEEDBACK_DATE_TITLE, PRIORITY_TITLE, STATUS_TITLE, TOPIC_TITLE


class CliError(ValueError):
    def __init__(self, message, *, code=None, uncertain=False):
        super().__init__(message)
        self.code = code
        self.uncertain = uncertain


def require(condition, message):
    if not condition:
        raise CliError(message)


def cli_command():
    binary = shutil.which("wecom-cli")
    if binary and Path(binary).suffix.lower() not in (".cmd", ".bat", ".ps1"):
        return [binary]
    node = shutil.which("node")
    candidates = []
    if binary:
        candidates.append(Path(binary).parent / "node_modules/@wecom/cli/bin/wecom.js")
    if os.environ.get("LOCALAPPDATA"):
        cache = Path(os.environ["LOCALAPPDATA"]) / "npm-cache/_npx"
        for path in sorted(cache.glob("*/node_modules/@wecom/cli/bin/wecom.js")):
            try:
                pkg = json.loads((path.parent.parent / "package.json").read_text(encoding="utf8"))
            except (OSError, ValueError):
                continue
            if pkg.get("name") == "@wecom/cli" and pkg.get("version") == "1.3.4":
                candidates.append(path)
    for path in candidates:
        if node and path.is_file():
            return [node, str(path)]
    raise CliError("请安装 Node.js 和 @wecom/cli，并用运行工作台的账户完成企微 CLI 授权。")


DOC_ID = re.compile(r"[A-Za-z0-9_\-]{5,200}\Z")


def document_ref(value):
    """Extract a document ID and the optional child/view selected in a share link."""
    require(isinstance(value, str), "请提供企微智能表格链接或文档 ID。")
    value = value.strip()
    if DOC_ID.fullmatch(value):
        return value, "", ""
    url = urlsplit(value)
    require(url.scheme == "https" and url.netloc.lower() == "doc.weixin.qq.com",
            "请使用 doc.weixin.qq.com 的 HTTPS 智能表格链接。")
    match = re.fullmatch(r"/smartsheet/([A-Za-z0-9_\-]{5,200})/?", url.path)
    require(match, "智能表格链接缺少文档 ID。")
    query = parse_qs(url.query)
    return match[1], query.get("tab", [""])[0], query.get("viewId", [""])[0]


def _sheet(ref, title):
    if isinstance(ref, dict):
        docid, _, _ = document_ref(ref["docid"])
        if ref.get("sheet_id"):
            return {"docid": docid, "sheet_id": ref["sheet_id"]}
        title = ref.get("sheet_title")
    else:
        docid, _, _ = document_ref(ref)
    require(isinstance(title, str) and title.strip(), "请选择需要同步的子表。")
    return {"docid": docid, "sheet_title": title}


def template_field(raw):
    kind, title = raw["field_type"], raw["field_title"]
    require(kind not in {"reference", "two_way_link_records", "lookup", "formula"},
            f"模板字段「{title}」引用其他字段或表，须先配置其关联。")
    out = {"field_title": title, "field_type": kind}
    for key, value in raw.items():
        if not key.startswith("property_"):
            continue
        prop = copy.deepcopy(value)
        if "cascade_option" in prop:
            cascade = prop.pop("cascade_option")
            require(not cascade.get("target") and not cascade.get("sources"),
                    f"模板字段「{title}」使用跨字段联动选项。")
        for option in prop.get("options", []):
            option.pop("id", None)
        out[key] = prop
    return out


def customer_fields(fields):
    """Configure new-row metadata while preserving editable template columns and option styles."""
    result = [template_field(field) for field in fields]
    columns = {f["field_title"]: f for f in result}
    required = (FEEDBACK_DATE_TITLE, CREATOR_TITLE, PRIORITY_TITLE, TOPIC_TITLE, STATUS_TITLE)
    missing = [name for name in required if name not in columns]
    require(not missing, "客户模板缺少字段：" + "、".join(missing))
    require(len(columns) == len(result), "客户模板中有重名字段。")
    date = columns[FEEDBACK_DATE_TITLE]
    require(date["field_type"] in ("created_time", "date_time"), "反馈日期需要日期或创建时间列。")
    if date["field_type"] == "date_time":
        date.setdefault("property_date_time", {})["auto_fill"] = True
    creator = columns[CREATOR_TITLE]
    require(creator["field_type"] in ("user", "created_user", "text"), "创建人列无法转换为系统创建人。")
    creator.pop("property_user", None)
    creator.pop("property_text", None)
    creator["field_type"] = "created_user"
    for name, default in ((PRIORITY_TITLE, "一般"), (TOPIC_TITLE, None), (STATUS_TITLE, "未处理")):
        column = columns[name]
        require(column["field_type"] == "single_select", f"客户模板的「{name}」应为单选列。")
        if default:
            options = column.get("property_single_select", {}).get("options", [])
            require(sum(o.get("text") == default for o in options) == 1, f"「{name}」须有唯一的「{default}」选项。")
    return result


class ManualTransport:
    _lock = threading.Lock()
    _next_call = 0.0

    def __init__(self, command=None, interval=5.1):
        self.command = command
        self.interval = interval
        self._media_digests = {}

    def _run(self, args, body=None, *, write=False, cwd=None):
        command = self.command or cli_command()
        args = list(args)
        if body is not None:
            args.extend(["--json", json.dumps(body, ensure_ascii=False, separators=(",", ":"))])
        with self._lock:
            for attempt in range(1 if write else 3):
                time.sleep(max(0, ManualTransport._next_call - time.monotonic()))
                ManualTransport._next_call = time.monotonic() + self.interval
                try:
                    result = subprocess.run(
                        command + args, capture_output=True, encoding="utf8", errors="replace",
                        timeout=100, cwd=cwd, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    )
                    data = json.loads(result.stdout)
                    if not isinstance(data, dict):
                        raise ValueError()
                except (OSError, ValueError, subprocess.TimeoutExpired):
                    raise CliError("CLI 响应中断或格式异常，请核对企微操作结果。", uncertain=write) from None
                error = data.get("error")
                code = data.get("errcode") or (error.get("code") if isinstance(error, dict) else None)
                if str(code) == "850005" and not write and attempt < 2:
                    time.sleep(15 * (attempt + 1))
                    continue
                if str(code) == "640211" and not write and attempt == 0:
                    # A second complete read has resolved this intermittent response on live sheets.
                    time.sleep(5)
                    continue
                if result.returncode or code or error:
                    message = str((error.get("message") if isinstance(error, dict) else None) or data.get("errmsg") or "")
                    if args[:2] == ["smartsheet", "create"]:
                        partial = re.search(r"https://doc\.weixin\.qq\.com/smartsheet/([A-Za-z0-9_-]+)", message)
                        if partial:
                            url = "https://doc.weixin.qq.com/smartsheet/" + partial[1]
                            raise CliError(f"企微已创建文档，但模板初始化未完成。请检查 {url}。", uncertain=True)
                    label = str(code) if re.fullmatch(r"-?\d+", str(code)) else "未知"
                    operation = " ".join(a for a in args[:3] if not a.startswith("--"))
                    raise CliError(f"企微 CLI {operation} 请求失败（{label}），请检查授权、权限和请求频率。",
                                   code=code, uncertain=write and (not code or str(code).startswith("-")))
                return data

    def inspect_document(self, url_or_id):
        docid, selected_sheet, view = document_ref(url_or_id)
        data = self._run(["smartsheet", "get"], {"docid": docid})
        sheets = [{"id": s["sheet_id"], "title": s["title"], "type": s["type"]}
                  for s in data.get("sheets", []) if s.get("sheet_id") and s.get("title")]
        require(sheets and data.get("name"), "企微未返回文档名称或子表清单。")
        return {"docid": docid, "title": data["name"], "sheets": sheets,
                "url": f"https://doc.weixin.qq.com/smartsheet/{docid}",
                "sheet_id": selected_sheet, "view_id": view}

    def search_documents(self, query="", cursor=None):
        """Read one page of accessible smart sheets, or search their titles."""
        require(isinstance(query, str) and len(query) <= 256, "请输入 256 字以内的表名关键词。")
        require(cursor is None or isinstance(cursor, str) and len(cursor) <= 4096,
                "搜索游标无效，请重新搜索。")
        query = query.strip()
        if query:
            command = ["doc", "search"]
            body = {"keywords": [query], "doc_types": ["smartsheet"], "search_scope": "title"}
            collection, kind, name, link = "docs", "doc_type", "doc_name", "url"
        else:
            command = ["disk", "files", "search"]
            body = {"file_types": ["smartsheet"], "search_type": "file", "sort_by": "modify_time"}
            collection, kind, name, link = "files", "type", "file_name", "doc_url"
        body["limit"] = 50
        if cursor:
            body["cursor"] = cursor
        page = self._run(command, body)
        rows = page.get(collection, [])
        require(isinstance(rows, list) and not page.get("warning"), "搜索结果不完整，请刷新重试。")
        require(page.get(collection + "_count", len(rows)) == len(rows), "返回的搜索结果数量不一致，请刷新重试。")
        more = page.get("has_more", False)
        require(isinstance(more, bool), "搜索结果的分页标记无效。")
        next_cursor = page.get("next_cursor") if more else None
        if more:
            require(isinstance(next_cursor, str) and 0 < len(next_cursor) <= 4096 and next_cursor != cursor,
                    "未取得有效的下一页游标，请刷新重试。")
        items = {}
        for row in rows:
            require(isinstance(row, dict), "搜索结果格式异常，请刷新重试。")
            if row.get(kind) != "smartsheet":
                continue
            docid, title = row.get("docid"), row.get(name)
            require(isinstance(docid, str) and DOC_ID.fullmatch(docid) and isinstance(title, str) and title.strip(),
                    "返回的智能表缺少有效文档 ID 或表名，请刷新重试。")
            if docid in items:
                continue
            url = f"https://doc.weixin.qq.com/smartsheet/{docid}"
            supplied_url = row.get(link)
            if isinstance(supplied_url, str):
                # Only keep the official document's own share parameter.
                try:
                    checked, _, _ = document_ref(supplied_url)
                    code = parse_qs(urlsplit(supplied_url).query).get("scode", [])
                    if checked == docid and code:
                        url += "?" + urlencode({"scode": code[0]})
                except ValueError:
                    pass
            items[docid] = {"docid": docid, "title": title, "url": url}
        return {"items": list(items.values()), "next_cursor": next_cursor}

    def create_from_template(self, template_docid, template_sheet, title, *, customer_defaults=False,
                             on_sending=None, on_created=None, resume=None):
        require(isinstance(title, str) and bool(title.strip()), "请填写新 A 表的企业名称。")
        raw = self.fields(template_docid, template_sheet)
        fields = customer_fields(raw) if customer_defaults else [template_field(f) for f in raw]
        require(fields, "模板没有可复制的字段。")
        if resume is None:
            # Unique initial titles also identify ambiguous remote creates after a lost acknowledgement.
            initial_title = template_sheet
            if customer_defaults or template_sheet == "智能表1":
                initial_title = "模板初始化-" + uuid.uuid4().hex[:16]
            if on_sending:
                on_sending(initial_title)
            try:
                data = self._run(["smartsheet", "create"], {"name": title.strip(), "sheet_title": initial_title,
                                 "fields": fields}, write=True)
            except CliError as exc:
                if customer_defaults and exc.uncertain:
                    raise CliError(f"{exc} 请在工作台用同一企业名称重试，以续接本次建表。",
                                   code=exc.code, uncertain=True) from exc
                raise
            docid = data.get("docid")
        else:
            initial_title = resume["initial_sheet_title"]
            docid = resume["docid"]
        if not isinstance(docid, str) or not DOC_ID.fullmatch(docid):
            if customer_defaults:
                raise CliError("企微未返回新文档 ID。请在工作台用同一企业名称重试，以续接本次建表。", uncertain=True)
            raise CliError("企微未返回新文档 ID。请先按企业名称查找已创建的文档，再决定是否重试。", uncertain=True)
        require(docid != document_ref(template_docid)[0], "新文档 ID 与来源模板相同，无法继续建表。")
        try:
            if on_created and resume is None:
                on_created(docid, initial_title)
            doc = self.inspect_document(docid)
            require(doc["title"] == title.strip(), "新文档名称与企业名称不符。")
            sheets = [s for s in doc["sheets"] if s["type"] == "smartsheet"]
            require(len(sheets) == 1, "新文档中未找到唯一的客户数据子表。")
            sheet = sheets[0]
            require(sheet["title"] in (template_sheet, initial_title), "新文档子表名称与建表记录不符。")
            if sheet["title"] != template_sheet:
                self._run(["smartsheet", "sheets", "update"],
                          {"docid": docid, "sheet_id": sheet["id"], "new_sheet_title": template_sheet}, write=True)
                doc = self.inspect_document(docid)
                sheet = next(s for s in doc["sheets"] if s["id"] == sheet["id"] and s["title"] == template_sheet)
            ref = {"docid": docid, "sheet_title": sheet["title"], "sheet_id": sheet["id"]}
            require([template_field(f) for f in self.fields(ref)] == fields, "新文档字段、顺序或选项不符。")
            doc["sheet_id"] = sheet["id"]
            return doc
        except (ValueError, StopIteration, KeyError) as exc:
            url = f"https://doc.weixin.qq.com/smartsheet/{docid}"
            recovery = "在工作台用同一企业名称重试" if customer_defaults else "使用「接入已有表」恢复"
            raise CliError(f"新 A 表已创建，验证未完成。请检查 {url} 后{recovery}。", uncertain=True) from exc

    def _pages(self, ref, title, resource, limit):
        scope = _sheet(ref, title)
        key = {"fields": "field_id", "records": "record_id", "views": "view_id"}[resource]
        out, seen, cursors = [], set(), set()
        cursor, total = None, None
        while True:
            body = {**scope, "limit": limit}
            if resource == "records":
                body["key_type"] = "field_title"
            if cursor is not None:
                body["cursor"] = cursor
            data = self._run(["smartsheet", resource, "list"], body)
            require(not data.get("warning"), "读取结果包含警告，请重试完整读取。")
            chunk = data.get(resource)
            if (chunk is None or chunk == []) and resource == "records" and not out and not data.get("has_more"):
                sheet = ref.get("sheet_title") if isinstance(ref, dict) else title
                require(sheet and data.get("total", 0) == 0, "空表快照缺少子表名称或行数不一致。")
                sql = "SELECT COUNT(*) AS n FROM `" + sheet.replace("`", "``") + "`"
                count = self._run(["smartsheet", "records", "query", "--docid", scope["docid"], "--sql", sql])
                blocks = count.get("values", [])
                require(len(blocks) == 1, "未能独立确认空表行数。")
                block = json.loads(blocks[0]) if isinstance(blocks[0], str) else blocks[0]
                require(isinstance(block, dict) and block.get("rows") == [{"n": 0}], "两次读取的空表状态不一致。")
                return []
            require(isinstance(chunk, list), "企微返回的分页数据缺少列表。")
            reported = data.get("total")
            if reported is not None:
                require(isinstance(reported, int) and reported >= 0 and total in (None, reported),
                        "读取期间总数发生变化，请重试。")
                total = reported
            for item in chunk:
                rid = item.get(key)
                require(rid and rid not in seen, "分页数据中有重复或缺失的 ID。")
                seen.add(rid)
                out.append(item)
            if not data.get("has_more"):
                require(len(out) == total, "企微分页总数与读到的数量不一致。")
                return out
            cursor = data.get("next_cursor")
            require(chunk and cursor and cursor not in cursors, "企微分页游标重复或缺失。")
            cursors.add(cursor)

    def fields(self, ref, sheet_title=None):
        return self._pages(ref, sheet_title, "fields", 100)

    def rows(self, ref, sheet_title=None, *, fields=()):
        # Records list can omit system columns from values while returning their
        # actual creation time and display name in the record's own metadata.
        system = {f["field_title"]: f["field_type"] for f in fields
                  if f["field_type"] in ("created_user", "created_time")}
        result = {}
        for record in self._pages(ref, sheet_title, "records", 200):
            values = dict(record.get("values", {}))
            for title, kind in system.items():
                if kind == "created_user":
                    name = record.get("creator_name")
                    if isinstance(name, str) and name.strip():
                        values[title] = [{"userName": name}]
                elif not values.get(title) and record.get("create_time"):
                    values[title] = record["create_time"]
            result[record["record_id"]] = values
        return result

    def check_company(self, ref, fields):
        require(fields and fields[0]["field_title"] == "企业名称", "请把 B 表的「企业名称」移到第一列。")
        views = self._pages(ref, None, "views", 100)
        view = next((v for v in views if v["view_id"] == ref["view_id"]), None) if ref.get("view_id") else next(
            (v for v in views if v.get("view_type") == "grid"), None)
        require(view, "请检查 B 表选择的视图。")
        prop = view.get("property", {})
        visible = prop.get("field_visibility", {})
        def is_visible(field):
            return all(visible.get(field[key], True) for key in ("field_id", "field_title"))
        require(is_visible(fields[0]), "请在 B 表选定的视图中显示「企业名称」。")
        # Some CLI versions expose only physical field order and per-view visibility.
        # If an explicit view order is supplied, use its first visible field as well.
        order = prop.get("field_order") or prop.get("column_order") or view.get("field_order") or view.get("column_order")
        if order:
            require(isinstance(order, list), "无法确认 B 表选定视图的列顺序。")
            by_key = {field[key]: field for field in fields for key in ("field_title", "field_id")}
            for key in order:
                if isinstance(key, dict):
                    key = key.get("field_id") or key.get("field_title")
                require(isinstance(key, str) and key in by_key, "B 表选定视图的列顺序包含未知字段。")
                field = by_key[key]
                if is_visible(field):
                    require(field == fields[0], "请将「企业名称」移至 B 表选定视图的第一列。")
                    break
            else:
                raise CliError("B 表选定视图的列顺序未包含可见的企业名称。")

    def write(self, docid, sheet_title, action, records):
        require(action in {"update", "add"} and 1 <= len(records) <= 200, "无效的记录操作。")
        return self._run(["smartsheet", "records", action],
                         {**_sheet(docid, sheet_title), "key_type": "field_title", "records": records}, write=True)

    def add(self, ref, values):
        data = self.write(ref, None, "add", [{"values": values}])
        records = data.get("records") or []
        if not (len(records) == 1 and isinstance(records[0], dict) and records[0].get("record_id")):
            raise CliError("新增已提交，企微未返回唯一的行 ID。请在人工队列核对。", uncertain=True)
        return records[0]["record_id"]

    def update(self, ref, record_id, values):
        self.write(ref, None, "update", [{"record_id": record_id, "values": values}])

    def signature(self, field, raw):
        """Return a JSON-compatible, document-independent value for comparison."""
        kind = field["field_type"]
        if raw is None or raw == "" or raw == []:
            return ""
        if kind in ("text", "email", "phone_number", "barcode"):
            if isinstance(raw, str):
                return raw
            require(isinstance(raw, list) and all(isinstance(x, dict) and isinstance(x.get("text"), str)
                    and set(x) <= {"type", "text"} and x.get("type", "text") in ("text", 1) for x in raw),
                    "文本含有无法无损写回的格式或链接。")
            return "".join(x["text"] for x in raw)
        if kind in ("single_select", "select"):
            require(isinstance(raw, list) and all(isinstance(x, dict) and isinstance(x.get("text"), str) for x in raw),
                    "选择字段的值缺少选项名称。")
            labels = [x["text"] for x in raw]
            require(kind != "single_select" or len(labels) == 1, "单选字段含多个值。")
            return labels[0] if kind == "single_select" else sorted(labels)
        if kind in ("date_time", "created_time", "modified_time"):
            require(isinstance(raw, str) and re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d", raw),
                    "日期格式无法无损转换。")
            return raw
        if kind in ("number", "percentage", "progress", "currency"):
            require(type(raw) in (int, float) and math.isfinite(raw), "数值字段格式异常。")
            return raw
        if kind == "checkbox":
            require(type(raw) is bool, "复选框格式异常。")
            return raw
        if kind == "url":
            require(isinstance(raw, list) and all(isinstance(x, dict) and isinstance(x.get("link"), str) for x in raw),
                    "链接缺少地址。")
            return [{"link": x["link"], "text": x.get("text", "")} for x in raw]
        if kind == "user":
            require(isinstance(raw, list) and all(isinstance(x, dict) and x.get("userId") for x in raw),
                    "人员字段缺少可匹配的企业用户 ID。")
            return [{"userId": x["userId"]} for x in raw]
        if kind in ("image", "attachment"):
            return [[title, self._digest(kind, url)] for title, url in _media_refs(kind, raw)]
        raise CliError(f"字段「{field['field_title']}」的类型 {kind} 需要人工配置。")

    def encode(self, field, raw, ref=None):
        kind = field["field_type"]
        sig = self.signature(field, raw)
        if sig == "":
            if kind in {"select", "single_select", "user", "image", "attachment", "url"}:
                return []
            if kind in {"text", "date_time", "barcode", "phone_number", "email"}:
                return ""
            raise CliError(f"字段「{field['field_title']}」需要人工确认清空方式。")
        if kind in ("select", "single_select"):
            options = field.get("property_" + kind, {}).get("options", [])
            ids = {}
            for opt in options:
                label = opt.get("text")
                require(label not in ids, f"字段「{field['field_title']}」存在同名选项。")
                ids[label] = opt.get("id")
            labels = [sig] if isinstance(sig, str) else sig
            require(all(ids.get(s) for s in labels), f"请在目标字段「{field['field_title']}」补齐源表选项。")
            return [{"id": ids[s], "text": s} for s in labels]
        if kind in ("image", "attachment"):
            require(ref, "写入附件需要指定目标文档。")
            result = []
            for title, url in _media_refs(kind, raw):
                data = self._media_bytes(kind, url)
                with tempfile.TemporaryDirectory(prefix="wecom-media-") as directory:
                    suffix = Path(title).suffix
                    filename = "upload" + (suffix if re.fullmatch(r"\.[a-zA-Z0-9]{1,12}", suffix) else ".bin")
                    path = Path(directory) / filename
                    path.write_bytes(data)
                    upload = self._run(["smartsheet", "images" if kind == "image" else "files", "upload"],
                                       {"docid": _sheet(ref, None)["docid"], "file_path": str(path)}, write=True)
                target = upload.get("url")
                require(isinstance(target, str) and target, "上传未返回目标附件地址。")
                result.append({"title": title, "imageUrl" if kind == "image" else "fileUrl": target})
            return result
        require(kind not in ("created_time", "modified_time"), "系统维护的时间字段只读。")
        return sig

    def _digest(self, kind, url):
        key = (kind, url)
        if key not in self._media_digests:
            data = self._media_bytes(kind, url)
            if kind == "image":
                try:
                    from PIL import Image
                    with Image.open(io.BytesIO(data)) as picture:
                        require(picture.width * picture.height <= 24_000_000 and getattr(picture, "n_frames", 1) == 1,
                                "图片过大或含多帧，请在人工队列处理。")
                        pixels = picture.convert("RGBA")
                        digest = hashlib.sha256(f"{pixels.width}x{pixels.height}:".encode() + pixels.tobytes()).hexdigest()
                except ImportError:
                    raise CliError("处理图片需要 Pillow，请运行 python -m pip install Pillow。") from None
                except (OSError, Image.DecompressionBombError):
                    raise CliError("图片内容无法验证。") from None
            else:
                digest = hashlib.sha256(data).hexdigest()
            if len(self._media_digests) >= 1024:
                self._media_digests.clear()
            self._media_digests[key] = digest
        return self._media_digests[key]

    def _media_bytes(self, kind, url):
        if kind == "attachment":
            parts = urlsplit(url)
            require(parts.scheme == "https" and parts.netloc.lower() == "drive.weixin.qq.com",
                    "仅支持可通过企微微盘下载的附件。")
            with tempfile.TemporaryDirectory(prefix="wecom-download-") as directory:
                data = self._run(["disk", "files", "download", "--output-dir", directory], {"url": url}, cwd=directory)
                raw_path = data.get("file_path")
                require(isinstance(raw_path, str) and raw_path, "微盘未返回附件文件。")
                path = (Path(directory) / raw_path).resolve()
                require(path.is_relative_to(Path(directory).resolve()) and path.is_file() and path.stat().st_size <= MEDIA_LIMIT,
                        "附件下载未完成、文件路径异常或超过 50 MB。")
                return path.read_bytes()
        _image_url(url)
        try:
            request = Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept": "image/*"})
            with build_opener(_ImageRedirect()).open(request, timeout=25) as response:
                _image_url(response.geturl())
                content = response.read(MEDIA_LIMIT + 1)
        except (OSError, URLError):
            raise CliError("企微图片下载失败，请检查访问权限。") from None
        require(0 < len(content) <= MEDIA_LIMIT, "图片内容为空或超过 50 MB。")
        return content


MEDIA_LIMIT = 50 * 1024 * 1024


def _media_refs(kind, raw):
    require(isinstance(raw, list), "附件字段格式异常。")
    out = []
    for item in raw:
        require(isinstance(item, dict), "附件格式异常。")
        url = item.get("imageUrl" if kind == "image" else "fileUrl")
        title = item.get("title")
        require(isinstance(url, str) and url and isinstance(title, str) and title, "附件缺少名称或地址。")
        out.append((title, url))
    return out


def _image_url(url):
    parts = urlsplit(url)
    require(parts.scheme == "https" and parts.hostname and parts.hostname.endswith(".qpic.cn")
            and parts.netloc.lower() == parts.hostname, "图片需要企微 CDN 的 HTTPS 地址。")


class _ImageRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _image_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)
