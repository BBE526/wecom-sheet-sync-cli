"""Register explicitly selected WeCom smart sheets under the workspace job lease."""
from collections import Counter

from .manual_transport import DOC_ID


MAX_SELECTIONS = 100


def selected_documents(body):
    items = body.get("selections")
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_SELECTIONS:
        raise ValueError(f"每次请选择 1 至 {MAX_SELECTIONS} 张智能表。")
    documents = {}
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("所选文档格式有误，请重新勾选。")
        docid = item.get("docid")
        sheet_id = item.get("sheet_id", "")
        expected = item.get("expected_status")
        if not isinstance(docid, str) or not DOC_ID.fullmatch(docid):
            raise ValueError("所选文档 ID 有误，请重新勾选。")
        if not isinstance(sheet_id, str) or len(sheet_id) > 200:
            raise ValueError("所选数据子表 ID 有误，请重新选择。")
        if expected not in (None,"available","ignored","active","paused"):
            raise ValueError("表的接入状态无效，请刷新选择。")
        if docid in documents and documents[docid] != (sheet_id,expected):
            raise ValueError("同一客户文档的子表或状态不一致，请确认选择。")
        documents[docid] = (sheet_id,expected)
    return documents


def register_selected(app, jid, body, tr):
    # The app imports this module to dispatch this job. Resolve its shared
    # worksheet selector at call time so link and search registration stay aligned.
    from .manual_app import sheet_ref

    picks = selected_documents(body)
    target = app.store.setting("target")
    if not target:
        raise ValueError("请先配置 B 总表。")
    clients = app.store.all_clients()
    target_docs = {b["docid"] for b in app.store.targets()}
    ignored = app.store.ignored_docids()
    detached = app.store.detached_refs()
    enrolled = {c["a"]["docid"]: c for c in clients}
    existing_names = {c["name"] for c in clients}
    results = {}
    refs = {}
    names = {}

    for index, (docid, (sheet_id,expected)) in enumerate(picks.items(), 1):
        app.store.progress(jid, "running", f"正在核对所选文档 {index}/{len(picks)}")
        row = {"docid": docid, "client_title": docid}
        results[docid] = row
        if docid in target_docs:
            row.update(client_title=target["name"], status="failed", message="此文档是 B 总表，无法接入为 A 表。")
            continue
        if docid in enrolled:
            client = enrolled[docid]
            row.update(client_title=client["name"], client_id=client["id"], enabled=client["enabled"])
            if client["b"]["docid"] != target["docid"]:
                row.update(status="failed",message=f"此 A 表已关联「{client['b']['name']}」，请在该总表使用更换关联操作。")
            elif expected is not None and expected != ("active" if client["enabled"] else "paused"):
                row.update(status="failed",message="接入状态已变化，请刷新后再选择。")
            elif sheet_id and sheet_id != client["a"]["sheet_id"]:
                row.update(status="failed", message=f"此文档已接入子表「{client['a']['sheet_title']}」。")
            else:
                state = "已启用" if client["enabled"] else "已暂停"
                row.update(status="existing", message=f"已接入 · {state}")
            continue
        status = "ignored" if docid in ignored else "available"
        if expected is not None and expected != status:
            row.update(status="failed",message="接入状态已变化，请刷新后再选择。")
            continue
        if docid in ignored and expected != "ignored":
            row.update(status="failed", message="此表已设为暂不接入，请在不接入视图选择要重新关联的表。")
            continue
        try:
            document = tr.inspect_document(docid)
            if document["docid"] != docid or not document.get("title"):
                raise ValueError("返回的文档身份或名称与所选文档不符，请刷新搜索结果。")
            names[docid] = row["client_title"] = document["title"]
            choices = [{"id": s["id"], "title": s["title"]} for s in document["sheets"] if s["type"] == "smartsheet"]
            if not choices:
                raise ValueError("文档中没有可接入的数据子表。")
            available_ids = {s["id"] for s in choices}
            prior = detached.get(docid)
            if prior:
                if sheet_id and sheet_id != prior["sheet_id"]:
                    raise ValueError(f"原有配对指向「{prior['sheet_title']}」，请使用原数据子表重新接入。")
                if prior["sheet_id"] not in available_ids:
                    raise ValueError(f"找不到原先接入的子表「{prior['sheet_title']}」，请先恢复该子表再接入。")
                sheet_id = prior["sheet_id"]
            if (not sheet_id and len(choices) > 1) or (sheet_id and sheet_id not in available_ids):
                row.update(status="needs_sheet", choices=choices, message="请选择本次接入的数据子表。")
            else:
                refs[docid] = sheet_ref(document, url=prior.get("url", "") if prior else "", sheet_id=sheet_id)
        except (KeyError, TypeError):
            row.update(status="failed", message="企微返回的文档信息不完整，请刷新后重试。")
        except Exception as exc:
            row.update(status="failed", message=str(exc))

    # A document title supplies 企业名称. Two newly selected documents with the
    # same title must not gain precedence just because one was inspected first.
    title_counts = Counter(names.values())
    completed = []
    for docid, row in results.items():
        name = names.get(docid)
        if name and (name in existing_names or title_counts[name] > 1):
            row.pop("choices", None)
            row.update(status="failed", message="存在同名企业文档，请先区分文档名称后重试。")
        elif docid in refs:
            try:
                client_id = app.store.register(refs[docid])
                row.update(status="registered", client_id=client_id, enabled=True,
                           message=f"已接入并启用 · {refs[docid]['sheet_title']}")
            except Exception as exc:
                row.update(status="failed", message=str(exc))
        completed.append(row)
        app.store.progress(jid, "running", f"已处理 {len(completed)}/{len(picks)} 张表", completed)

    counts = Counter(r["status"] for r in completed)
    pending = counts["needs_sheet"] + counts["failed"]
    message = (f"本次接入 {counts['registered']} 张，原已接入 {counts['existing']} 张，"
               f"待选子表 {counts['needs_sheet']} 张，失败 {counts['failed']} 张。")
    app.store.progress(jid, "partial" if pending else "done", message, completed)
