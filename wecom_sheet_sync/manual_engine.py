"""Row-ID based, manually triggered synchronization of member-owned WeCom sheets."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field

from .constants import (
    B_TO_A_SYNC_TITLES, COMPANY_TITLE, CREATOR_TITLE, DEFAULT_STATUS_TEXT, DESCRIPTION_TITLE,
    FEEDBACK_DATE_TITLE, PRIORITY_TITLE, STATUS_TITLE, TOPIC_TITLE,
)


NEW_ROW_DEFAULTS = {PRIORITY_TITLE: "一般", STATUS_TITLE: DEFAULT_STATUS_TEXT}
SHARED_TITLES = (TOPIC_TITLE, PRIORITY_TITLE)


class NeedsReview(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def _empty(value):
    if isinstance(value, list):
        return not value or all(isinstance(item, dict) and item.get("text") == "" and
                                set(item) <= {"type", "text"} for item in value)
    return value is None or value == "" or value == {}


def _index(fields):
    indexed = {item["field_title"]: item for item in fields}
    if len(indexed) != len(fields) or not all(indexed):
        raise NeedsReview("schema", "表中有重名列或空列名，需先确认字段对应关系。")
    return indexed


def _kind(field):
    return field["field_type"].lower().removeprefix("field_type_")


def _fingerprint(value):
    data = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(data).hexdigest()


def _row_label(row, rid):
    """Give the operator readable evidence without downloading media to make labels."""
    def plain(value):
        if isinstance(value, list):
            return "".join(str(x.get("text", "")) for x in value if isinstance(x, dict))
        return str(value) if isinstance(value, (str, int, float)) else ""

    pieces = []
    for keys in ((DESCRIPTION_TITLE, "需求描述", "描述"), (FEEDBACK_DATE_TITLE,), (STATUS_TITLE,)):
        value = next((plain(row[k]) for k in keys if k in row and plain(row[k])), "")
        if value:
            pieces.append(" ".join(value.split())[:65])
    return " · ".join([*pieces, rid])


def _validate_schema(source, target):
    if not source:
        raise NeedsReview("schema", "A 表未读取到业务字段。")
    if next(iter(target), None) != COMPANY_TITLE or _kind(target[COMPANY_TITLE]) != "text":
        raise NeedsReview("schema", "请将 B 表的文本列「企业名称」放在第一列。")
    if COMPANY_TITLE in source:
        raise NeedsReview("schema", "A 表也有「企业名称」字段，需另取列名以保留 A 文档标题和原字段。")
    for title, field in source.items():
        if title not in target:
            raise NeedsReview("schema", f"B 表缺少 A 字段「{title}」，请补齐后重新预览。")
        kinds = (_kind(field), _kind(target[title]))
        if title == CREATOR_TITLE and kinds == ("user", "text"):
            continue
        if kinds[0] != kinds[1] and kinds not in {("created_time", "date_time"), ("created_user", "text")}:
            raise NeedsReview("schema", f"「{title}」在两张表中的字段类型不同，请核对。")


@dataclass
class Change:
    kind: str
    source: str
    target: str
    values: dict = field(default_factory=dict)
    expected: dict = field(default_factory=dict)
    encoded: dict = field(default_factory=dict)
    previous: dict = field(default_factory=dict)


def _delta(transport, change, title, raw, from_field, to_field, current, ref):
    try:
        if _kind(from_field) in ("user", "created_user") and _kind(to_field) == "text":
            # Plain B text represents the source's display names, never its account identifiers.
            system_creator = _kind(from_field) == "created_user"
            if _empty(raw) and not system_creator:
                raw = ""
            else:
                if not isinstance(raw, list) or not raw or not all(isinstance(x, dict) for x in raw):
                    raise ValueError("企微未返回可识别的创建人姓名。")
                names = [x.get("userName") or (x.get("name") if system_creator else None) for x in raw]
                if not all(isinstance(name, str) and name.strip() for name in names):
                    raise ValueError("企微未返回可识别的创建人姓名。")
                raw = "、".join(names)
            expected = raw
        else:
            expected = transport.signature(from_field, raw)
        existing = transport.signature(to_field, current)
        if expected == existing and not (change.kind == "add" and not _empty(raw)):
            if change.kind == "add":
                change.expected[title] = expected  # Reject unexpected defaults before binding.
            return
        # Encoding plain fields performs all target-side checks (including option IDs).
        # Media encoding uploads files, so only its read-only signature runs in preview.
        if _kind(to_field) not in ("image", "attachment"):
            change.encoded[title] = transport.encode(to_field, raw, ref)
    except Exception as exc:
        raise NeedsReview("cell", f"核对「{title}」时遇到问题：{exc}") from exc
    change.values[title] = raw
    change.expected[title] = expected
    if title in SHARED_TITLES and change.kind in ("update_a", "update_b"):
        change.previous[title] = existing


def _shared_directions(transport, af, bf, a, b, pair, baselines, observed):
    """Compare each field with its last common value, scoped to this exact A/B pair."""
    directions, conflicts = {}, []
    for title in SHARED_TITLES:
        if title not in af:
            continue
        key = (*pair, title)
        try:
            av = transport.signature(af[title], a.get(title))
            bv = transport.signature(bf[title], b.get(title))
        except Exception as exc:
            raise NeedsReview("cell", f"核对「{title}」时遇到问题：{exc}") from exc
        if av == bv:
            if key not in baselines or baselines[key] != av:
                observed[key] = av
            directions[title] = "skip"
        elif key in baselines and av == baselines[key]:
            directions[title] = "to_a"
        elif key in baselines and bv == baselines[key]:
            directions[title] = "to_b"
        else:
            directions[title] = "skip"
            conflicts.append(dict(title=title, a=av, b=bv))
    return directions, conflicts


def _changes(transport, client, source, target, af, bf, a, b, directions=None):
    extra = [k for k, v in a.items() if k not in af and not _empty(v)]
    if extra:
        raise NeedsReview("schema", "记录含未列入字段清单的 A 数据：" + "、".join(extra))
    initializing = b is None
    outbound = Change("add" if initializing else "update_b", source, target)
    inbound = Change("update_a", source, target)
    before = b or {}
    _delta(transport, outbound, COMPANY_TITLE, client["name"], bf[COMPANY_TITLE],
           bf[COMPANY_TITLE], before.get(COMPANY_TITLE), client["b"])
    for title, source_field in af.items():
        shared = directions.get(title) if directions else None
        if shared == "skip":
            continue
        if shared == "to_a" or (not initializing and title in B_TO_A_SYNC_TITLES):
            _delta(transport, inbound, title, b.get(title), bf[title], source_field, a.get(title), client["a"])
        else:
            _delta(transport, outbound, title, a.get(title), source_field, bf[title], before.get(title), client["b"])
    return [change for change in (outbound, inbound) if change.values]


def _has_customer_input(row, af):
    for title, value in row.items():
        if _empty(value) or title in (FEEDBACK_DATE_TITLE, CREATOR_TITLE):
            continue
        if title in af and _kind(af[title]) in ("created_time", "created_user", "modified_time", "modified_user"):
            continue
        if title in NEW_ROW_DEFAULTS and _is_default_option(value, NEW_ROW_DEFAULTS[title]):
            continue
        return True
    return False


def _is_default_option(value, label):
    return (isinstance(value, list) and len(value) == 1 and isinstance(value[0], dict)
            and value[0].get("text") == label)


def _initial_defaults(transport, client, rid, row, af):
    fill = Change("fill_defaults", rid, "")
    for title, label in NEW_ROW_DEFAULTS.items():
        if title not in af or _kind(af[title]) != "single_select":
            raise NeedsReview("schema", f"新客户表中的「{title}」应为单选列。")
        if _empty(row.get(title)):
            _delta(transport, fill, title, [{"text": label}], af[title], af[title], row.get(title), client["a"])
    return fill


def _source_rows(transport, ref, af):
    if any(_kind(f) in ("created_user", "created_time") for f in af.values()):
        return transport.rows(ref, fields=af.values())
    return transport.rows(ref)


class Result:
    def __init__(self, apply):
        self.data = {"apply": apply, "counts": dict.fromkeys(
            ("added", "updated_a", "updated_b", "filled_defaults", "unchanged", "excluded", "ignored", "review"), 0), "details": []}

    def record(self, kind, source="", target="", message="", **extra):
        key = {"add": "added", "update_a": "updated_a", "update_b": "updated_b",
               "fill_defaults": "filled_defaults"}.get(kind, kind)
        self.data["counts"][key] += 1
        self.data["details"].append(dict(kind=kind, source_id=source, target_id=target,
                                         message=message, **extra))

    def review(self, code, message, source="", target="", candidates=None, labels=None, evidence=""):
        self.record("review", source, target, message, code=code, candidates=candidates or [],
                    candidate_labels=labels or {}, evidence=evidence)

    def changed(self, change):
        message = "首次同步补齐 A 表默认值" if change.kind == "fill_defaults" else ""
        self.record(change.kind, change.source, change.target, message, fields=list(change.values))


def _apply(store, transport, client, changes, af, bf, result):
    # Confirm all acknowledgements for a sheet against one fresh paginated read.
    # Add intents stay open until their own row and all submitted values round-trip.
    acknowledged = {"a": [], "b": []}
    initialized = {}
    confirmed = {}
    # Only fetch a fresh destination snapshot for a side receiving shared-field edits.
    # This guards edits made while the initial A and B snapshots were being collected.
    before_write = {}
    for change in changes:
        adding = change.kind == "add"
        side = "a" if change.kind in ("update_a", "fill_defaults") else "b"
        ref = client[side]
        fields = af if side == "a" else bf
        intent = False
        try:
            if change.previous:
                if side not in before_write:
                    before_write[side] = (_source_rows(transport, ref, af) if side == "a" else transport.rows(ref))
                row_id = change.source if side == "a" else change.target
                latest = before_write[side].get(row_id)
                if latest is None or any(transport.signature(fields[k], latest.get(k)) != old
                                         for k, old in change.previous.items()):
                    result.review("readback", f"{side.upper()} 行在准备写入时已变化，请重新预览。", change.source, change.target)
                    continue
            values = {k: change.encoded[k] if k in change.encoded else transport.encode(fields[k], v, ref)
                      for k, v in change.values.items()}
            if adding:
                store.begin_add(client["id"], change.source)
                intent = True
                rid = transport.add(ref, values)
                if not isinstance(rid, str) or not rid:
                    raise ValueError("企微未返回新增记录的 ID。")
                change.target = rid
            else:
                transport.update(ref, change.source if side == "a" else change.target, values)
            acknowledged[side].append(change)
        except Exception as exc:
            if intent and str(getattr(exc, "code", None)) in {"850003", "850005", "640027"} and not getattr(exc, "uncertain", True):
                # Explicit authorization, rate-limit or invalid-parameter rejection.
                store.cancel_add(client["id"], change.source)
                intent = False
            result.review("uncertain_add" if intent else "write_error",
                          f"同步「{'、'.join(change.values)}」时遇到问题：{exc}",
                          change.source, change.target)

    for side, written in acknowledged.items():
        if not written:
            continue
        fields = af if side == "a" else bf
        try:
            rows = _source_rows(transport, client["a"], af) if side == "a" else transport.rows(client["b"])
        except Exception as exc:
            for change in written:
                result.review("uncertain_add" if change.kind == "add" else "readback",
                              f"写入后重读{side.upper()}表失败：{exc}", change.source, change.target)
            continue
        for change in written:
            try:
                observed = rows.get(change.source if side == "a" else change.target)
                if observed is None:
                    raise ValueError("重读时未找到写入的记录。")
                mismatches = [k for k, expected in change.expected.items()
                              if transport.signature(fields[k], observed.get(k)) != expected]
                if mismatches:
                    raise ValueError("读回值存在差异：" + "、".join(mismatches))
                if change.kind == "add":
                    store.finish_add(client["id"], change.source, change.target)
                if change.kind == "fill_defaults":
                    initialized[change.source] = observed
                else:
                    confirmed.update({(change.source, change.target, k): change.expected[k]
                                      for k in SHARED_TITLES if k in change.expected})
                result.changed(change)
            except Exception as exc:
                result.review("uncertain_add" if change.kind == "add" else "readback",
                              str(exc), change.source, change.target)
    return initialized, confirmed


def _prepare_first_adds(store, transport, client, staged, af, bf, result, decision_evidence):
    # A user may have selected a priority or processing status after the first list call.
    # Build the patch from a fresh A snapshot and submit only still-empty fields.
    try:
        latest = _source_rows(transport, client["a"], af)
        excluded = store.excluded_sources(client, {rid: latest[rid] for rid in staged if rid in latest})
    except Exception as exc:
        for rid in staged:
            result.review("read_error", f"补默认值前重读 A 表失败：{exc}", rid)
        return []
    changes = []
    fills = []

    def still_approved(rid, row):
        expected = staged[rid]
        if expected and decision_evidence("historical_match", rid, "", row) != expected:
            result.review("readback", "已确认另建的 A 行在同步期间发生变化，请重新预览并核对。", rid)
            return False
        return True

    for rid in staged:
        row = latest.get(rid)
        if rid in excluded:
            result.record("excluded", rid, message="预置行已跳过")
            continue
        if row is None or not _has_customer_input(row, af) or not still_approved(rid, row):
            continue
        try:
            fill = _initial_defaults(transport, client, rid, row, af)
            additions = _changes(transport, client, rid, "", af, bf, {**row, **fill.values}, None)
            if fill.values:
                fills.append(fill)
            else:
                changes.extend(additions)
        except NeedsReview as exc:
            result.review(exc.code, str(exc), rid)
    verified, _ = _apply(store, transport, client, fills, af, bf, result)
    excluded = store.excluded_sources(client, verified) if verified else set()
    for rid, row in verified.items():
        if rid in excluded or not _has_customer_input(row, af) or not still_approved(rid, row):
            continue
        try:
            changes.extend(_changes(transport, client, rid, "", af, bf, row, None))
        except NeedsReview as exc:
            result.review(exc.code, str(exc), rid)
    return changes


def sync_client(store, transport, client, apply=False):
    """Preview or execute the same plan. Registration supplies the actual workbook title.

    The caller serializes jobs and decisions across processes. The transport rejects
    partial snapshots. Only explicit operator approval can recreate a missing target.
    """
    result = Result(apply)
    try:
        af = _index(transport.fields(client["a"]))
        b_list = transport.fields(client["b"])
        bf = _index(b_list)
        _validate_schema(af, bf)
        try:
            transport.check_company(client["b"], b_list)
        except ValueError as exc:
            raise NeedsReview("schema", str(exc)) from exc
        a_rows = _source_rows(transport, client["a"], af)
        b_rows = transport.rows(client["b"])
        is_template_row = store.template_matcher()
        bindings = store.bindings(client["id"])
        baselines = store.field_baselines(client["id"])
        pending = store.pending(client["id"])
        # An unresolved write still needs verification even if a stale ignore exists.
        ignored = store.ignored_review_sources(client["id"]) - pending
        eligible_rows = {rid: row for rid, row in a_rows.items() if rid not in ignored} if ignored else a_rows
        excluded = store.excluded_sources(client, eligible_rows)
        approved = store.approved_sources(client["id"])
        claimed = store.claimed_targets(client["b"]) | set(bindings.values())
        same_company = [rid for rid, row in b_rows.items() if rid not in claimed and
                        transport.signature(bf[COMPANY_TITLE], row.get(COMPANY_TITLE)) == client["name"] and
                        not is_template_row(row)]
        labels = {rid: _row_label(b_rows[rid], rid) for rid in same_company}
        # Keep changing transport data conservative. An attachment URL changing may
        # request another confirmation, but can never authorize a different value.
        candidate_state = _fingerprint({rid: {key: value for key, value in b_rows[rid].items()
                                              if key == COMPANY_TITLE or key in af} for rid in same_company})
    except Exception as exc:
        result.review(exc.code if isinstance(exc, NeedsReview) else "read_error", str(exc))
        return result.data

    changes = []
    staged = {}
    observed = {}
    def decision_evidence(code, rid, old_target, row=None):
        if row is None:
            row = a_rows.get(rid)
        if row is not None and code == "historical_match" and client.get("customer_defaults"):
            # An interrupted default fill is part of the confirmed new row. Every
            # other material edit still invalidates the operator's approval.
            row = dict(row)
            for title, label in NEW_ROW_DEFAULTS.items():
                if _empty(row.get(title)) or _is_default_option(row[title], label):
                    row[title] = [{"text": label}]
        return _fingerprint([client["id"], client["name"], rid, row, code, old_target, candidate_state])

    for rid in dict.fromkeys([*a_rows, *bindings, *pending, *approved]):
        target = bindings.get(rid, "")
        if rid in ignored:
            result.record("ignored", rid, target, "已按人工设置跳过此条反馈")
            continue
        source = a_rows.get(rid)
        if rid in excluded:
            if source is not None:
                result.record("excluded", rid, target, "预置行已跳过")
            continue
        usable_source = source is not None and any(not _empty(v) for v in source.values())
        managed_new = bool(client.get("customer_defaults") and not target and rid not in pending)
        if managed_new and usable_source and not _has_customer_input(source, af):
            continue
        before = b_rows.get(target) if target else None
        decision = ""
        if usable_source and before is None and rid not in pending:
            decision = "missing_b" if target else ("historical_match" if same_company else "")
        evidence = decision_evidence(decision, rid, target) if decision else ""
        authorized = rid in approved and store.allow_new(client["id"], rid, decision, evidence)
        if rid in pending:
            proof = decision_evidence("uncertain_add", rid, target)
            if not usable_source:
                result.review("uncertain_add", "上次新增尚未核实，A 行已消失或清空。请先核对并恢复 A 行后重新预览。",
                              rid, target, evidence=proof)
                continue
            message = "上次新增尚未核实，请先在 B 全表查找这条记录。"
            if not same_company:
                message += ("找到后核对企业名称。若确认未创建，可在 B 手工补录完整 A 行，"
                            "保留状态和回复并填写企业名称，再重新预览并关联。")
            else:
                message += "请核对企业名称、反馈内容和处理信息，再关联对应行。"
            result.review("uncertain_add", message, rid, target, same_company, labels, proof)
            continue
        if source is None:
            if target:
                message = ("未找到已配对的 A 记录，B 行已保留。" if before is not None
                           else "已配对的 A、B 两行都未找到，请核对是否有意移除。")
                result.review("missing_a", message, rid, target)
            continue
        source_empty = not usable_source
        if source_empty and not target:
            continue
        if source_empty:
            result.review("empty_a", "已配对的 A 记录被整行清空，请核对后再同步。", rid, target)
            continue
        if decision and not authorized:
            if decision == "missing_b":
                result.review("missing_b", "已配对的 B 行消失，请核对后选择重建或关联。",
                              rid, target, same_company, labels, evidence)
            else:
                result.review("historical_match", f"A 行「{_row_label(source, rid)}」在 B 中有同企业待配对记录，"
                              "请选择对应行或确认新建。", rid, candidates=same_company, labels=labels, evidence=evidence)
            continue
        if before is not None and all(_empty(before.get(title)) for title in af):
            source_has_intake = any(not _empty(source.get(title)) for title in af if title not in B_TO_A_SYNC_TITLES)
            source_has_reply = any(not _empty(source.get(title)) for title in af if title in B_TO_A_SYNC_TITLES)
            if _empty(before.get(COMPANY_TITLE)) or (source_has_intake and source_has_reply):
                result.review("empty_b", "已配对的 B 行业务内容已清空，请先核对，以免覆盖 A 中的处理信息。", rid, target)
                continue
        try:
            if managed_new:
                fill = _initial_defaults(transport, client, rid, source, af)
                if fill.values:
                    # Validate both sides before committing any defaults to A.
                    additions = _changes(transport, client, rid, target, af, bf, {**source, **fill.values}, None)
                    if apply:
                        staged[rid] = evidence
                    else:
                        changes.extend([fill, *additions])
                    continue
            directions, conflicts = {}, []
            if before is not None:
                directions, conflicts = _shared_directions(transport, af, bf, source, before, (rid, target), baselines, observed)
                if conflicts:
                    titles = "、".join(item["title"] for item in conflicts)
                    result.record("review", rid, target, f"「{titles}」在 A、B 中的值不同，无法判断该保留哪边。",
                                  code="field_conflict", conflicts=conflicts,
                                  evidence=_fingerprint([client["id"], rid, target, conflicts]))
            row_changes = _changes(transport, client, rid, target, af, bf, source, before, directions)
            if row_changes:
                changes.extend(row_changes)
            elif not conflicts:
                result.record("unchanged", rid, target)
        except NeedsReview as exc:
            result.review(exc.code, str(exc), rid, target)

    if apply:
        if staged:
            changes.extend(_prepare_first_adds(store, transport, client, staged, af, bf, result, decision_evidence))
        _, confirmed = _apply(store, transport, client, changes, af, bf, result)
        observed.update(confirmed)
    else:
        for change in changes:
            result.changed(change)
    if observed:
        store.save_field_baselines(client["id"], observed)
    for item in result.data["details"]:
        source_id = item["source_id"]
        if item["kind"] == "review" and source_id in a_rows:
            item["source_label"] = _row_label(a_rows[source_id], source_id)
        elif item.get("code") == "missing_a":
            target_id = item["target_id"]
            item["source_label"] = "B 行 " + _row_label(b_rows.get(target_id, {}), target_id)
        if item.get("code") == "uncertain_add" and not item.get("evidence"):
            item["evidence"] = decision_evidence("uncertain_add", source_id, item["target_id"])
    return result.data
