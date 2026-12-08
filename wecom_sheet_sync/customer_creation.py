"""Provision the fixed customer template and its two local-only examples."""
from __future__ import annotations

import re

from .constants import DESCRIPTION_TITLE, PRIORITY_TITLE
from .manual_transport import CliError, require


def _template_samples(tr, template, policy):
    require((template["docid"], template["sheet_id"]) == (policy["docid"], policy["sheet_id"]),
            "客户模板与配置的数据子表不一致。")
    seeds = policy["seeds"]
    require(len(seeds) == 2 and len({s["id"] for s in seeds}) == len({s["description"] for s in seeds}) == 2,
            "客户模板必须指定两条不同的预置行。")
    fields = {f["field_title"]: f for f in tr.fields(template)}
    rows = tr.rows(template)
    for s in seeds:
        row = rows.get(s["id"])
        require(row is not None, "在指定模板中找不到已确认的预置行。")
        require(tr.signature(fields[DESCRIPTION_TITLE], row.get(DESCRIPTION_TITLE)) == s["description"]
                and tr.signature(fields[PRIORITY_TITLE], row.get(PRIORITY_TITLE)) == s["priority"],
                "模板提示或填写示例的内容、优先级已改变，请核对模板。")
    return fields, {s["id"]: rows[s["id"]] for s in seeds}


def _recover_document(tr, title, marker):
    cursor = None
    visited = set()
    while True:
        page = tr.search_documents(title, cursor)
        for item in page["items"]:
            if item["title"] != title:
                continue
            doc = tr.inspect_document(item["docid"])
            if doc["title"] == title and any(s["title"] == marker and s["type"] == "smartsheet" for s in doc["sheets"]):
                return doc["docid"]
        cursor = page["next_cursor"]
        if not cursor or cursor in visited:
            break
        visited.add(cursor)
    raise ValueError(f"上次建表结果待核实。请在企微查找「{title}」，待包含子表「{marker}」的文档可搜索后再重试。")


def _prepare_document(store, tr, title, template, state):
    def before_create(initial_sheet_title):
        state["initial_sheet_title"] = initial_sheet_title
        store.save_customer_creation(title, state)

    def document_created(docid, initial_sheet_title):
        state.update(docid=docid, initial_sheet_title=initial_sheet_title)
        store.save_customer_creation(title, state)

    marker = state.get("initial_sheet_title")
    if marker and not state.get("docid"):
        document_created(_recover_document(tr, title, marker), marker)
    try:
        return tr.create_from_template(template["docid"], template["sheet_title"], title,
                                       customer_defaults=True, on_sending=before_create, on_created=document_created,
                                       resume=state if state.get("docid") else None)
    except CliError as exc:
        if not state.get("docid") and state.get("initial_sheet_title"):
            partial = re.search(r"https://doc\.weixin\.qq\.com/smartsheet/([A-Za-z0-9_-]+)", str(exc))
            if partial:
                document_created(partial[1], state["initial_sheet_title"])
            elif not exc.uncertain and str(exc.code) in {"850003", "850005", "640027", "851003"}:
                store.save_customer_creation(title, None)
        raise


def _expected_sample(tr, source_fields, destination, row):
    """Fields managed by the server may differ from the source's original blank values."""
    expected = {}
    for name, field in destination.items():
        if field["field_type"] in {"created_time", "created_user", "modified_time", "modified_user"}:
            continue
        require(name in source_fields, f"模板中找不到新表字段「{name}」。")
        value = tr.signature(source_fields[name], row.get(name))
        if value == "" and field.get("property_date_time", {}).get("auto_fill"):
            continue
        expected[name] = value
    return expected


def _check_sample(tr, destination, expected, row):
    for name, value in expected.items():
        require(tr.signature(destination[name], row.get(name)) == value, f"预置行字段「{name}」读回结果与模板不同。")


def create_customer(app, jid, tr, title, template, policy):
    """Run under the manual job lease; persist each non-idempotent write before submission."""
    from .manual_app import sheet_ref

    store = app.store
    store.progress(jid, "running", "正在核对客户模板与两条预置内容")
    source_fields, samples = _template_samples(tr, template, policy)
    key = [template["docid"], template["sheet_id"], *samples]
    state = store.customer_creation(title) or {"template": key, "seeds": {}}
    require(state.get("template") == key, "未完成的建表任务使用了其他模板，请先核对。")
    store.progress(jid, "running", f"正在为「{title}」准备模板列和下拉选项")
    doc = _prepare_document(store, tr, title, template, state)
    ref = sheet_ref(doc, sheet_id=doc["sheet_id"])
    require(ref["name"] == title and ref["docid"] == state.get("docid")
            and ref["docid"] != template["docid"], "新建文档身份与建表任务不一致。")
    store.progress(jid, "running", f"正在写入并核验「{title}」的两条预置行")
    destination = {f["field_title"]: f for f in tr.fields(ref)}
    require(list(destination) == list(source_fields), "新客户表的列与模板顺序不符。")
    existing = tr.rows(ref)
    expected = {}
    for seed, row in samples.items():
        values = _expected_sample(tr, source_fields, destination, row)
        expected[seed] = values
        ids = [rid for rid, observed in existing.items()
               if tr.signature(destination[DESCRIPTION_TITLE], observed.get(DESCRIPTION_TITLE)) == values[DESCRIPTION_TITLE]]
        saved = state["seeds"].get(seed)
        if saved or ids:
            require(len(ids) == 1 and (not saved or ids == [saved]), "已提交的预置行发生变化，请核对客户表后重试。")
            _check_sample(tr, destination, values, existing[ids[0]])
            state["seeds"][seed] = ids[0]
            if state.get("adding") == seed:
                state.pop("adding")
            store.save_customer_creation(title, state)
            continue
        if state.get("adding") == seed:
            raise ValueError(f"「{title}」的预置行新增结果待核实。请打开 {ref['url']} 核对内容，"
                             f"若确实缺少，请补录「{values[DESCRIPTION_TITLE]}」及模板优先级后重试。")
        payload = {name: tr.encode(destination[name], row.get(name), ref)
                   for name, value in values.items() if value != "" or destination[name]["field_type"] in {"single_select", "select"}}
        state["adding"] = seed
        store.save_customer_creation(title, state)
        try:
            rid = tr.add(ref, payload)
        except CliError as exc:
            if not exc.uncertain and str(exc.code) in {"850003", "850005", "640027", "851003"}:
                state.pop("adding")
                store.save_customer_creation(title, state)
            raise
        state["seeds"][seed] = rid
        state.pop("adding")
        store.save_customer_creation(title, state)
    after = tr.rows(ref)
    seed_ids = list(state["seeds"].values())
    require(len(seed_ids) == len(set(seed_ids)) == 2, "企微返回的预置行 ID 不唯一。")
    for seed, rid in state["seeds"].items():
        require(rid in after, "写入后尚未找到该预置行，请稍后重试。")
        _check_sample(tr, destination, expected[seed], after[rid])
    store.complete_customer_creation(title, ref, seed_ids)
    store.progress(jid, "done", f"已接入 {title} · {ref['sheet_title']}，两条预置行已核实并排除同步。"
                   "请打开新表，在表格视图的工具栏选择「行高 → 高」。每张新表设置一次即可。",
                   [dict(client_title=title, url=ref["url"])])
    return ref
