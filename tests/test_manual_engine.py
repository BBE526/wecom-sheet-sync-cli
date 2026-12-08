import copy
import unittest
from unittest.mock import patch

from wecom_sheet_sync.constants import PRIORITY_TITLE, TOPIC_TITLE
from wecom_sheet_sync.manual_engine import sync_client
from wecom_sheet_sync.manual_transport import ManualTransport


def column(title, kind="text", labels=()):
    field = {"field_title": title, "field_type": kind}
    if labels:
        field["property_" + kind] = {"options": [{"text": opt} for opt in labels]}
    return field


class FakeStore:
    def __init__(self):
        self.maps = {}
        self.intents = set()
        self.approved = {}
        self.exclusions = set()
        self.ignored = set()
        self.baselines = {}

    def field_baselines(self, client):
        return dict(self.baselines.get(client, {}))

    def save_field_baselines(self, client, values):
        for source, target, _ in values:
            assert self.maps.get((client, source)) == target
        self.baselines.setdefault(client, {}).update(values)

    def excluded_sources(self, client, rows):
        return {s for c, s in self.exclusions if c == client["id"]}

    def ignored_review_sources(self, client):
        return {s for c, s in self.ignored if c == client}

    def template_matcher(self):
        return lambda row: row.get("描述") == "完整模板示例"

    def bindings(self, client):
        return {s: t for (c, s), t in self.maps.items() if c == client}

    def claimed_targets(self, ref):
        return set(self.maps.values())

    def pending(self, client):
        return {s for c, s in self.intents if c == client}

    def begin_add(self, client, source):
        assert (client, source) not in self.intents
        self.intents.add((client, source))

    def cancel_add(self, client, source):
        self.intents.remove((client, source))

    def finish_add(self, client, source, target):
        assert target not in self.maps.values()
        self.maps[client, source] = target
        self.intents.remove((client, source))
        self.approved.pop((client, source), None)

    def approved_sources(self, client):
        return {s for c, s in self.approved if c == client}

    def allow_new(self, client, source, code, evidence):
        if code and self.approved.get((client, source)) == (code, evidence):
            return True
        self.approved.pop((client, source), None)
        return False


class FakeTransport:
    def __init__(self):
        self.schemas = {"a": [column("描述"), column("状态", "single_select", ["待办", "完成"]),
                              column("处理回复"), column("客户自定义")] }
        self.schemas["b"] = [column("企业名称"), *copy.deepcopy(self.schemas["a"]), column("内部备注")]
        self.data = {"a": {}, "b": {}}
        self.writes = []
        self.lost_ack = False
        self.fail_readback = False
        self.default_reply = ""
        self.company_hidden = False
        self.sequence = 0

    def fields(self, ref):
        return self.schemas[ref["docid"]]

    def check_company(self, ref, fields):
        if self.company_hidden:
            raise ValueError("企业名称已隐藏")

    def rows(self, ref, *, fields=()):
        if self.writes and self.fail_readback:
            raise ValueError("重读失败")
        return copy.deepcopy(self.data[ref["docid"]])

    def signature(self, field, raw):
        if isinstance(raw, list):
            return "".join(item["text"] for item in raw)
        return raw if raw is not None else ""

    def encode(self, field, raw, ref):
        if field["field_type"] == "single_select":
            text = self.signature(field, raw)
            if text and text not in [o["text"] for o in field["property_single_select"]["options"]]:
                raise ValueError("请补充选项。")
            return [{"id": ref["docid"] + text, "text": text}] if text else []
        return raw or ""

    def add(self, ref, values):
        self.sequence += 1
        rid = "new" + str(self.sequence)
        self.data[ref["docid"]][rid] = copy.deepcopy(values)
        if self.default_reply:
            self.data[ref["docid"]][rid].setdefault("处理回复", self.default_reply)
        self.writes.append(("add", rid))
        if self.lost_ack:
            raise RuntimeError("连接中断")
        return rid

    def update(self, ref, rid, values):
        self.data[ref["docid"]][rid].update(values)
        self.writes.append(("update", rid))


class ManualEngineTest(unittest.TestCase):
    def setUp(self):
        self.store = FakeStore()
        self.transport = FakeTransport()
        self.a = self.transport.data["a"]
        self.b = self.transport.data["b"]
        self.client = {"id": "c", "name": "客户甲", "a": {"docid": "a"}, "b": {"docid": "b"}}

    def sync(self, apply=False):
        return sync_client(self.store, self.transport, self.client, apply)

    def configure_defaults(self):
        self.client["customer_defaults"] = True
        for key in ("a", "b"):
            self.transport.schemas[key].append(column(PRIORITY_TITLE, "single_select", ["一般", "高"]))
            status = next(f for f in self.transport.schemas[key] if f["field_title"] == "状态")
            status["property_single_select"]["options"].append({"text": "未处理"})

    def shared_pair(self):
        for fields in self.transport.schemas.values():
            fields.append(column(TOPIC_TITLE, "single_select", ["需求", "BUG", "其他"]))
            fields.append(column(PRIORITY_TITLE, "single_select", ["一般", "高", "低"]))
        self.a["row"] = {"描述": "反馈", TOPIC_TITLE:[{"text":"需求"}], PRIORITY_TITLE:[{"text":"一般"}]}
        self.assertEqual(self.sync(True)["counts"]["added"],1)
        return self.store.maps["c","row"]

    def test_both_select_fields_move_in_either_direction_and_clear(self):
        bid = self.shared_pair()
        for side, other, updates in [(self.b[bid],self.a["row"],("BUG","高")), (self.a["row"],self.b[bid],("其他","低")),
                                     (self.b[bid],self.a["row"],("",""))]:
            original = copy.deepcopy(other)
            side_name = "a" if other is self.a["row"] else "b"
            for name, text in zip((TOPIC_TITLE,PRIORITY_TITLE), updates):
                side[name] = [{"id":"foreign-option","text":text}] if text else []
            before = self.store.field_baselines("c")
            for _ in range(2):
                self.assertEqual(self.sync()["counts"]["updated_"+side_name],1)
                self.assertEqual(self.store.field_baselines("c"),before)
                self.assertEqual(other,original)
            self.assertEqual(self.sync(True)["counts"]["updated_"+side_name],1)
            for name, text in zip((TOPIC_TITLE,PRIORITY_TITLE), updates):
                self.assertEqual(other[name], [{"id":side_name+text,"text":text}] if text else [])
                self.assertEqual(self.store.field_baselines("c")["row",bid,name],text)
            self.assertEqual(self.sync()["counts"]["unchanged"],1)

    def test_conflicting_field_stays_untouched_while_other_fields_sync(self):
        bid = self.shared_pair()
        self.a["row"][TOPIC_TITLE] = [{"text":"其他"}]
        self.b[bid][TOPIC_TITLE] = [{"text":"BUG"}]
        self.b[bid][PRIORITY_TITLE] = [{"text":"高"}]
        self.a["row"]["描述"] = "另一条描述"
        report = self.sync(True)
        counts = report["counts"]
        self.assertEqual((counts["review"], counts["updated_a"], counts["updated_b"]), (1,1,1))
        conflict = next(d for d in report["details"] if d.get("code") == "field_conflict")
        self.assertEqual(conflict["conflicts"],[dict(title=TOPIC_TITLE,a="其他",b="BUG")])
        self.assertEqual(self.a["row"][PRIORITY_TITLE][0]["text"],"高")
        self.assertEqual(self.b[bid]["描述"],"另一条描述")
        self.assertEqual(self.a["row"][TOPIC_TITLE],[{"text":"其他"}])
        self.assertEqual(self.b[bid][TOPIC_TITLE],[{"text":"BUG"}])
        self.assertEqual(self.store.field_baselines("c")["row",bid,TOPIC_TITLE],"需求")
        self.a["row"][TOPIC_TITLE] = [{"text":"BUG"}]
        self.assertEqual(self.sync()["counts"]["unchanged"],1)
        self.assertEqual(self.store.field_baselines("c")["row",bid,TOPIC_TITLE],"BUG")

    def test_opposite_edits_in_separate_columns_merge_in_one_run(self):
        bid = self.shared_pair()
        self.b[bid][TOPIC_TITLE] = [{"text":"其他"}]
        self.a["row"][PRIORITY_TITLE] = [{"text":"低"}]
        counts = self.sync(True)["counts"]
        self.assertEqual((counts["updated_a"],counts["updated_b"],counts["review"]),(1,1,0))
        self.assertEqual(self.a["row"][TOPIC_TITLE],[{"text":"其他","id":"a其他"}])
        self.assertEqual(self.b[bid][PRIORITY_TITLE],[{"text":"低","id":"b低"}])
        self.a["row"][TOPIC_TITLE] = [{"text":"BUG","id":"aBUG"}]
        self.b[bid][TOPIC_TITLE] = [{"text":"BUG","id":"bBUG"}]
        self.assertEqual(self.sync()["counts"]["unchanged"],1)
        self.assertEqual(self.store.field_baselines("c")["row",bid,TOPIC_TITLE],"BUG")

    def test_legacy_mismatch_and_readback_failure_do_not_establish_guessed_baseline(self):
        bid = self.shared_pair()
        self.store.baselines.clear()
        self.b[bid][TOPIC_TITLE] = []
        report = self.sync(True)
        self.assertEqual(report["counts"]["review"],1)
        self.assertEqual(report["details"][0]["conflicts"],[dict(title=TOPIC_TITLE,a="需求",b="")])
        self.assertEqual(self.store.field_baselines("c"),{("row",bid,PRIORITY_TITLE):"一般"})
        self.b[bid][TOPIC_TITLE] = [{"text":"需求"}]
        self.sync()
        self.b[bid][TOPIC_TITLE] = [{"text":"BUG"}]
        rows = self.transport.rows
        calls = []
        def fail_readback(ref):
            calls.append(ref["docid"])
            if calls.count("a")==3 and ref["docid"]=="a":
                raise ValueError("读取失败")
            return rows(ref)
        with patch.object(self.transport,"rows",side_effect=fail_readback):
            self.assertEqual(self.sync(True)["details"][0]["code"],"readback")
        self.assertEqual(self.store.field_baselines("c")["row",bid,TOPIC_TITLE],"需求")
        self.assertEqual(self.sync()["counts"]["unchanged"],1)
        self.assertEqual(self.store.field_baselines("c")["row",bid,TOPIC_TITLE],"BUG")

    def test_shared_destination_edited_during_planning_is_preserved(self):
        bid = self.shared_pair()
        self.b[bid][TOPIC_TITLE] = [{"text":"BUG"}]
        rows = self.transport.rows
        def edit_after_a_was_read(ref):
            if ref["docid"] == "b":
                self.a["row"][TOPIC_TITLE] = [{"text":"其他"}]
            return rows(ref)
        with patch.object(self.transport,"rows",side_effect=edit_after_a_was_read):
            self.assertEqual(self.sync(True)["details"][0]["code"],"readback")
        self.assertEqual(self.a["row"][TOPIC_TITLE],[{"text":"其他"}])
        self.assertEqual(self.sync()["details"][0]["code"],"field_conflict")

    def test_managed_first_sync_defaults_preview_apply_and_subsequent_user_changes(self):
        self.configure_defaults()
        self.a["1"] = {"描述": "新工单"}
        self.a["2"] = {"描述": "自己选了", PRIORITY_TITLE: [{"text": "高"}], "状态": [{"text": "完成"}]}
        self.a["3"] = {"描述": "部分已填", "状态": [{"text": "待办"}]}
        self.a["blank"] = {"创建人": [{"userName": "员工"}], "反馈日期": "2026-12-08 10:22:02",
                           "状态": [{"text": "未处理"}]}
        self.a["template"] = {"描述": "被排除的示例"}
        self.store.exclusions.add(("c", "template"))
        preview = self.sync()
        self.assertEqual((preview["counts"]["added"], preview["counts"]["filled_defaults"]), (3, 2))
        self.assertFalse(self.transport.writes or self.store.maps)
        self.assertEqual(self.sync(True)["counts"], preview["counts"])
        for rid, priority, status in [("1", "一般", "未处理"), ("2", "高", "完成"), ("3", "一般", "待办")]:
            target = self.store.maps["c", rid]
            self.assertEqual(self.a[rid][PRIORITY_TITLE][0]["text"], priority)
            self.assertEqual(self.a[rid]["状态"][0]["text"], status)
            self.assertEqual(self.b[target][PRIORITY_TITLE][0]["id"], "b" + priority)
            self.assertEqual(self.b[target]["状态"][0]["id"], "b" + status)
        target = self.store.maps["c", "1"]
        self.a["1"][PRIORITY_TITLE] = []
        self.b[target]["状态"] = []
        self.assertEqual(self.sync(True)["counts"]["filled_defaults"], 0)
        self.assertEqual(self.b[target][PRIORITY_TITLE], [])
        self.assertEqual(self.a["1"]["状态"], [])
        self.assertEqual(self.a["template"], {"描述": "被排除的示例"})

    def test_managed_historical_confirm_new_fills_defaults_but_restore_retains_values(self):
        self.configure_defaults()
        self.a.update({"history": {"描述": "新记录"}, "restore": {"描述": "以前的记录"}})
        self.store.maps["c", "restore"] = "deleted"
        self.b["orphan"] = {"企业名称": "客户甲", "描述": "旧记录", "状态": [{"text": "完成"}]}
        queued = self.sync(True)
        self.assertFalse(self.transport.writes)
        for item in queued["details"]:
            self.store.approved["c", item["source_id"]] = (item["code"], item["evidence"])
        applied = self.sync(True)
        self.assertEqual((applied["counts"]["added"], applied["counts"]["filled_defaults"]), (2, 1))
        self.assertEqual(self.b["orphan"]["状态"], [{"text": "完成"}])
        self.assertEqual(self.a["history"][PRIORITY_TITLE][0]["text"], "一般")
        self.assertNotIn("状态", self.a["restore"])
        self.assertNotIn(PRIORITY_TITLE, self.a["restore"])

    def test_confirmed_new_can_retry_after_only_default_fields_were_filled(self):
        from wecom_sheet_sync.manual_transport import CliError
        self.configure_defaults()
        self.a["1"] = {"描述": "实际反馈"}
        self.b["orphan"] = {"企业名称": "客户甲", "描述": "历史工单"}
        item = self.sync()["details"][0]
        self.store.approved["c", "1"] = (item["code"], item["evidence"])
        with patch.object(self.transport, "add", side_effect=CliError("限频", code=850005)):
            first = self.sync(True)
        self.assertEqual((first["counts"]["filled_defaults"], first["counts"]["review"]), (1, 1))
        second = self.sync(True)
        self.assertEqual((second["counts"]["filled_defaults"], second["counts"]["added"]), (0, 1))
        self.assertEqual(len(self.b), 2)

    def test_confirmed_new_cannot_be_used_after_feedback_changes_during_sync(self):
        self.configure_defaults()
        self.a["1"] = {"描述": "实际反馈"}
        self.b["orphan"] = {"企业名称": "客户甲", "描述": "历史工单"}
        item = self.sync()["details"][0]
        self.store.approved["c", "1"] = (item["code"], item["evidence"])
        rows = self.transport.rows
        def change_after_list(ref):
            snapshot = rows(ref)
            if ref["docid"] == "b":
                self.a["1"]["描述"] = "新内容"
            return snapshot
        with patch.object(self.transport, "rows", side_effect=change_after_list):
            first = self.sync(True)
        self.assertEqual(first["counts"]["review"], 1)
        self.assertFalse(self.transport.writes)
        self.assertEqual(self.sync(True)["details"][0]["code"], "historical_match")

    def test_managed_missing_option_on_either_table_prevents_all_writes(self):
        self.configure_defaults()
        self.a["1"] = {"描述": "实际反馈"}
        for side in ("a", "b"):
            field = next(f for f in self.transport.schemas[side] if f["field_title"] == PRIORITY_TITLE)
            with patch.dict(field, {"property_single_select": {"options": []}}):
                self.assertEqual(self.sync(True)["details"][0]["code"], "cell")
            self.assertFalse(self.transport.writes or self.store.intents or self.store.maps)

    def test_failed_default_commit_or_readback_can_be_safely_retried(self):
        self.configure_defaults()
        self.a["1"] = {"描述": "实际反馈"}
        with patch.object(self.transport, "update", side_effect=ValueError("失败")):
            self.assertEqual(self.sync(True)["details"][0]["code"], "write_error")
        self.assertFalse(self.b or self.store.intents)
        self.transport.fail_readback = True
        self.assertEqual(self.sync(True)["details"][0]["code"], "readback")
        self.assertFalse(self.b or self.store.intents)
        self.transport.fail_readback = False
        report = self.sync(True)
        self.assertEqual((report["counts"]["added"], report["counts"]["filled_defaults"]), (1, 0))
        self.assertEqual(self.b["new1"]["状态"][0]["text"], "未处理")

    def test_defaults_refresh_respects_edits_made_after_planning(self):
        self.configure_defaults()
        self.a["1"] = {"描述": "实际反馈"}
        rows = self.transport.rows
        def edit_before_write(ref):
            snapshot = rows(ref)
            if ref["docid"] == "b" and not self.b:
                self.a["1"]["状态"] = [{"text": "完成"}]
            return snapshot
        with patch.object(self.transport, "rows", side_effect=edit_before_write):
            report = self.sync(True)
        self.assertEqual((report["counts"]["added"], report["counts"]["filled_defaults"]), (1, 1))
        self.assertEqual(self.a["1"]["状态"], [{"text": "完成"}])
        self.assertEqual(self.b["new1"]["状态"][0]["text"], "完成")

    def test_only_native_creation_fields_receive_record_metadata(self):
        record = {"record_id": "1", "creator_name": "企微创建者", "create_time": "2026-12-08 10:20:41",
                  "updater_name": "后续编辑人", "values": {}}
        native = [column("创建人", "created_user"), column("反馈日期", "created_time")]
        ordinary = [column("创建人", "user"), column("反馈日期", "date_time")]
        transport = ManualTransport()
        with patch.object(transport, "_pages", return_value=[record]):
            self.assertEqual(transport.rows(self.client["a"], fields=native)["1"],
                             {"创建人": [{"userName": "企微创建者"}], "反馈日期": record["create_time"]})
            self.assertEqual(transport.rows(self.client["a"], fields=ordinary)["1"], {})
            self.assertEqual(record["values"], {})

    def test_new_duplicate_rows_seed_all_fields_and_directions_are_stable(self):
        for source in ("1", "2"):
            self.a[source] = {"状态": [{"id": "x", "text": "待办"}], "处理回复": "旧回复",
                              "描述": "同一内容", "客户自定义": "额外信息"}
        self.assertEqual(self.sync()["counts"]["added"], 2)
        self.assertFalse(self.store.maps or self.store.intents or self.transport.writes)
        self.assertEqual(self.sync(True)["counts"]["added"], 2)
        r1, r2 = (self.store.maps["c", s] for s in ("1", "2"))
        self.assertNotEqual(r1, r2)
        self.assertEqual(self.b[r1]["企业名称"], "客户甲")
        self.assertEqual(self.b[r1]["客户自定义"], "额外信息")
        self.assertEqual(self.b[r1]["状态"], [{"id": "b待办", "text": "待办"}])
        self.assertEqual(self.b[r1]["处理回复"], "旧回复")
        self.b[r1].update({"企业名称": "其他公司", "描述": "B 改了", "处理回复": "", "内部备注": "保留"})
        self.a["1"]["描述"] = "新内容"
        counts = self.sync(True)["counts"]
        self.assertEqual((counts["updated_a"], counts["updated_b"]), (1, 1))
        self.assertEqual(self.a["1"]["处理回复"], "")
        self.assertEqual(self.a["2"]["处理回复"], "旧回复")
        self.assertEqual((self.b[r1]["企业名称"], self.b[r1]["描述"], self.b[r1]["内部备注"]),
                         ("客户甲", "新内容", "保留"))
        self.assertEqual(self.sync(True)["counts"]["unchanged"], 2)

    def test_exclusions_never_send_template_content_or_overwrite_bound_history(self):
        self.store.exclusions.update({("c","instruction"),("c","example"),("c","removed")})
        self.store.maps.update({("c","example"):"historic",("c","removed"):"other"})
        self.a.update({"real":{"描述":"实际反馈"}, "example":{"描述":"编辑过的模板"},
                       "instruction":{"描述":"完整模板示例"}})
        self.b.update({"historic":{"描述":"原来真实的工单","处理回复":"须保留"},
                       "old_example":{"企业名称":"客户甲","描述":"完整模板示例"}})
        initial_a = copy.deepcopy(self.a)
        initial_b = copy.deepcopy(self.b)
        preview = self.sync()
        self.assertEqual((preview["counts"]["added"],preview["counts"]["excluded"],preview["counts"]["review"]),(1,2,0))
        result = self.sync(True)
        self.assertEqual(result["counts"],preview["counts"])
        self.assertEqual(self.a,initial_a)
        for key, row in initial_b.items():
            self.assertEqual(self.b[key],row)
        self.assertEqual(self.transport.writes,[("add","new1")])
        self.assertEqual(self.sync(True)["counts"]["unchanged"],1)

    def test_creator_names_and_date_cross_document_without_rewriting_identity(self):
        self.transport.schemas["a"].extend([column("创建人","created_user"),column("反馈日期","created_time")])
        self.transport.schemas["b"].extend([column("创建人"),column("反馈日期","date_time")])
        self.a["1"] = {"描述":"实际反馈","创建人":[{"userId":"enterprise-id","userName":"陈甲"}],
                       "反馈日期":"2026-12-08 09:12:30"}
        self.assertEqual(self.sync(True)["counts"]["added"],1)
        self.assertEqual(self.b["new1"]["创建人"],"陈甲")
        self.assertEqual(self.b["new1"]["反馈日期"],"2026-12-08 09:12:30")
        self.assertEqual(self.sync(True)["counts"]["unchanged"],1)
        self.transport.schemas["a"][-2]["field_type"] = "user"
        self.a["1"]["创建人"].append({"userId":"enterprise-id2","userName":"刘乙"})
        self.assertEqual(self.sync(True)["counts"]["updated_b"],1)
        self.assertEqual(self.b["new1"]["创建人"],"陈甲、刘乙")
        self.a["1"]["创建人"] = [{"userId":"id-without-name"}]
        self.assertEqual(self.sync(True)["details"][0]["code"],"cell")
        self.assertEqual(self.b["new1"]["创建人"],"陈甲、刘乙")

    def test_uncertain_add_cannot_be_blindly_retried_even_when_explicit_new_set(self):
        self.a["1"] = {"客户自定义": "有内容就导入"}
        self.transport.lost_ack = True
        report = self.sync(True)
        self.assertEqual(report["details"][0]["code"], "uncertain_add")
        self.assertEqual(len(self.b), 1)
        self.store.approved["c", "1"] = ("missing_b", "old")
        self.transport.lost_ack = False
        report = self.sync(True)
        self.assertEqual(report["details"][0]["candidates"], ["new1"])
        self.assertEqual(len(self.b), 1)
        self.assertFalse(self.store.maps)

    def test_readback_failure_keeps_add_intent(self):
        self.a["1"] = {"描述": "测试"}
        self.transport.fail_readback = True
        result = self.sync(True)
        self.assertEqual(result["counts"]["added"], 0)
        self.assertEqual(result["details"][0]["code"], "uncertain_add")
        self.assertEqual(self.store.intents, {("c", "1")})

    def test_explicit_rate_rejection_allows_retry(self):
        from wecom_sheet_sync.manual_transport import CliError
        from unittest.mock import patch
        self.a["1"] = {"描述": "测试"}
        with patch.object(self.transport, "add", side_effect=CliError("限频", code=850005)):
            report = self.sync(True)
        self.assertEqual(report["details"][0]["code"], "write_error")
        self.assertFalse(self.store.intents)
        self.assertEqual(self.sync(True)["counts"]["added"], 1)

    def test_unexpected_default_in_blank_processing_column_is_never_bound(self):
        self.a["1"] = {"描述": "反馈"}
        self.transport.default_reply = "自动回复"
        result = self.sync(True)
        self.assertEqual(result["details"][0]["code"], "uncertain_add")
        self.assertIn("处理回复", result["details"][0]["message"])
        self.assertFalse(self.store.maps)
        self.assertNotIn("处理回复", self.a["1"])

    def test_clear_all_business_columns_while_company_remains(self):
        self.a["1"] = {"描述": "反馈", "处理回复": "旧回复"}
        self.b["b1"] = {"企业名称": "客户甲"}
        self.store.maps["c", "1"] = "b1"
        result = self.sync(True)
        self.assertEqual(result["details"][0]["code"], "empty_b")
        self.assertFalse(self.transport.writes)

    def test_missing_or_historical_target_requires_decision_for_each_source(self):
        self.a.update({"1": {"描述": "第一条"}, "2": {"描述": "第二条"}})
        self.b.update({"old": {"企业名称": "客户甲"}, "other": {"企业名称": "客户甲"}})
        self.store.maps.update({("c", "1"): "deleted", ("other-client", "x"): "other"})
        report = self.sync(True)
        self.assertEqual([r["code"] for r in report["details"]], ["missing_b", "historical_match"])
        self.assertEqual([r["candidates"] for r in report["details"]], [["old"], ["old"]])
        self.assertFalse(self.transport.writes)
        review = report["details"][0]
        self.store.approved["c", "1"] = (review["code"], review["evidence"])
        self.assertEqual(self.sync(True)["counts"]["added"], 1)
        self.assertIn(self.store.maps["c", "1"], self.b)
        self.assertNotIn(("c", "2"), self.store.maps)

    def test_missing_option_or_column_is_reported_without_partial_row(self):
        self.a["1"] = {"描述": "新内容", "状态": [{"text": "新选项"}]}
        report = self.sync()
        self.assertEqual(report["details"][0]["code"], "cell")
        self.assertEqual(self.sync(True)["counts"]["added"], 0)
        self.assertFalse(self.store.intents or self.transport.writes)
        self.transport.schemas["a"].append(column("新字段"))
        self.assertEqual(self.sync(True)["details"][0]["code"], "schema")

    def test_approved_restore_expires_after_manual_replacement(self):
        self.a["1"] = {"描述": "反馈"}
        self.store.maps["c", "1"] = "missing"
        review = self.sync()["details"][0]
        self.store.approved["c", "1"] = (review["code"], review["evidence"])
        self.b["replacement"] = {"企业名称": "客户甲", "描述": "反馈"}
        fresh = self.sync(True)["details"][0]
        self.assertEqual(fresh["code"], "missing_b")
        self.assertEqual(fresh["candidates"], ["replacement"])
        self.assertNotEqual(fresh["evidence"], review["evidence"])
        self.assertFalse(self.transport.writes or self.store.approved)

    def test_approval_expires_if_original_b_reappears(self):
        self.a["1"] = {"描述": "反馈"}
        self.store.maps["c", "1"] = "old"
        review = self.sync()["details"][0]
        self.store.approved["c", "1"] = (review["code"], review["evidence"])
        self.b["old"] = {"企业名称": "客户甲", "描述": "反馈"}
        self.assertEqual(self.sync()["counts"]["unchanged"], 1)
        self.assertFalse(self.store.approved)
        del self.b["old"]
        self.assertEqual(self.sync(True)["details"][0]["code"], "missing_b")
        self.assertFalse(self.transport.writes)

    def test_review_evidence_tracks_content_across_stable_row_ids(self):
        self.a["1"] = {"描述": "工单"}
        self.b["old"] = {"企业名称": "客户甲", "描述": "备选"}
        first = self.sync()["details"][0]["evidence"]
        self.assertEqual(self.sync()["details"][0]["evidence"], first)
        self.b["old"]["描述"] = "另一工单"
        second = self.sync()["details"][0]["evidence"]
        self.assertNotEqual(first, second)
        self.a["1"]["描述"] = "客户修正"
        self.assertNotEqual(self.sync()["details"][0]["evidence"], second)

    def test_pending_with_missing_or_empty_source_never_has_bind_candidates(self):
        self.store.intents.add(("c", "1"))
        self.b["old"] = {"企业名称": "客户甲", "描述": "工单"}
        for exists in (False, True):
            if exists:
                self.a["1"] = {"描述": ""}
            fresh = self.sync(True)["details"][0]
            self.assertEqual(fresh["code"], "uncertain_add")
            self.assertEqual(fresh["candidates"], [])
            self.assertTrue(fresh["evidence"])
            self.assertEqual(self.store.intents, {("c", "1")})

    def test_whole_row_clear_missing_source_and_visible_company(self):
        self.a["1"] = {"处理回复": "不能丢"}
        self.store.maps.update({("c", "1"): "b1", ("c", "2"): "b2"})
        self.b["b1"] = {"内部备注": "保留"}
        self.b["b2"] = {"企业名称": "客户甲", "描述": "B 保留"}
        report = self.sync(True)
        self.assertEqual([item["code"] for item in report["details"]], ["empty_b", "missing_a"])
        self.assertFalse(self.transport.writes)
        self.transport.company_hidden = True
        self.assertEqual(self.sync()["details"][0]["code"], "schema")


if __name__ == "__main__":
    unittest.main()
