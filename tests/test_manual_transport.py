import io
import json
import unittest
from unittest.mock import Mock, patch

from wecom_sheet_sync.manual_transport import CliError, ManualTransport, document_ref, template_field


REF = {"docid": "s3_example", "sheet_id": "child1", "sheet_title": "反馈"}
TEXT = {"field_id": "field01", "field_type": "text", "field_title": "需求"}
SELECT = {
    "field_id": "field02", "field_type": "single_select", "field_title": "状态",
    "property_single_select": {"options": [{"id": "dst", "text": "完成", "style": 3}], "cascade_option": {}},
}


class ManualTransportTests(unittest.TestCase):
    def setUp(self):
        self.cli = ManualTransport()

    def test_share_link_selection_and_origin(self):
        self.assertEqual(document_ref("https://doc.weixin.qq.com/smartsheet/s3_example?tab=child1&viewId=v"),
                         ("s3_example", "child1", "v"))
        for link in ["http://doc.weixin.qq.com/smartsheet/s3_example",
                     "https://doc.weixin.qq.com@example.com/smartsheet/s3_example",
                     "https://other.test/smartsheet/s3_example"]:
            with self.assertRaises(CliError):
                document_ref(link)

    def test_complete_paginated_rows_with_stable_sheet_id(self):
        self.cli._run = Mock(side_effect=[
            {"records": [{"record_id": "a", "values": {"需求": "甲"}}], "has_more": True, "next_cursor": "p", "total": 2},
            {"records": [{"record_id": "b"}], "total": 2, "next": 2},
        ])
        self.assertEqual(self.cli.rows(REF), {"a": {"需求": "甲"}, "b": {}})
        body = self.cli._run.call_args.args[1]
        self.assertEqual(body["sheet_id"], "child1")
        self.assertEqual(body["cursor"], "p")

    def test_partial_snapshot_is_never_an_empty_result(self):
        for response in [{"records": [], "total": 5}, {"records": [], "total": 0, "warning": "partial"},
                         {"records": [{"record_id": "a"}, {"record_id": "a"}], "total": 2}]:
            self.cli._run = Mock(return_value=response)
            with self.assertRaises(CliError):
                self.cli.rows(REF)

    def test_verify_empty_snapshot_with_sql_string_or_object(self):
        for block in ['{"rows":[{"n":0}]}', {"rows": [{"n": 0}]}]:
            self.cli._run = Mock(side_effect=[{}, {"values": [block]}])
            self.assertEqual(self.cli.rows(REF), {})
            args, = self.cli._run.call_args.args
            self.assertIn("--sql", args)
        self.cli._run = Mock(side_effect=[{}, {"values": [{"rows": [{"n": 3}]}]}])
        with self.assertRaises(CliError):
            self.cli.rows(REF)

    def test_read_write_select_uses_destination_id(self):
        raw = [{"id": "source", "text": "完成"}]
        self.assertEqual(self.cli.signature(SELECT, raw), "完成")
        self.assertEqual(self.cli.encode(SELECT, raw), [{"id": "dst", "text": "完成"}])
        with self.assertRaises(CliError):
            self.cli.encode(SELECT, [{"id": "source", "text": "复核"}])
        with self.assertRaises(CliError):
            self.cli.signature(TEXT, [{"text": "链接", "type": "url", "url": "https://example.org"}])

    def test_unknown_types_and_nonportable_field_relations(self):
        with self.assertRaises(CliError):
            self.cli.signature({"field_type": "lookup", "field_title": "关联"}, ["value"])
        with self.assertRaises(CliError):
            template_field({"field_type": "formula", "field_title": "公式"})
        self.assertEqual(template_field(SELECT)["property_single_select"]["options"], [{"text": "完成", "style": 3}])
        self.assertEqual(SELECT["property_single_select"]["options"][0]["id"], "dst")

    def test_company_column_order_and_view_visibility(self):
        company = {**TEXT, "field_id": "company", "field_title": "企业名称"}
        self.cli._pages = Mock(return_value=[
            {"view_id": "visible", "view_type": "grid", "property": {"field_visibility": {"企业名称": True}}},
            {"view_id": "hidden", "view_type": "grid", "property": {"field_visibility": {"企业名称": False}}},
            {"view_id": "hidden_id", "view_type": "grid", "property": {"field_visibility": {"company": False}}},
            {"view_id": "reordered", "view_type": "grid", "property": {"field_order": ["field01", "company"]}},
        ])
        self.cli.check_company(REF, [company, TEXT])
        with self.assertRaises(CliError):
            self.cli.check_company(REF, [TEXT, company])
        with self.assertRaises(CliError):
            self.cli.check_company({**REF, "view_id": "hidden"}, [company])
        for view in ("hidden_id", "reordered"):
            with self.assertRaises(CliError):
                self.cli.check_company({**REF, "view_id": view}, [company, TEXT])

    def test_add_requires_ack_id_and_never_retries(self):
        self.cli._run = Mock(return_value={"records": [{}]})
        with self.assertRaises(CliError) as exc:
            self.cli.add(REF, {"需求": "甲"})
        self.assertTrue(exc.exception.uncertain)
        self.assertEqual(self.cli._run.call_count, 1)
        self.cli._run.return_value = {"records": [{"record_id": "newid"}]}
        self.assertEqual(self.cli.add(REF, {"需求": "乙"}), "newid")

    def test_template_uses_fields_only_and_recovers_created_url(self):
        self.cli.fields = Mock(side_effect=[[TEXT, SELECT], [TEXT, SELECT]])
        self.cli._run = Mock(return_value={"docid": "s3_target"})
        self.cli.inspect_document = Mock(return_value={
            "title": "客户乙", "docid": "s3_target", "sheets": [{"id": "a", "type": "smartsheet", "title": "反馈"}],
        })
        result = self.cli.create_from_template(REF["docid"], "反馈", "客户乙")
        self.assertEqual(result["sheet_id"], "a")
        payload = self.cli._run.call_args.args[1]
        self.assertEqual(set(payload), {"name", "fields", "sheet_title"})
        self.assertNotIn("field_id", payload["fields"][0])
        self.cli.fields = Mock(side_effect=[[TEXT, SELECT], [TEXT]])
        with self.assertRaisesRegex(CliError, "https://doc.weixin.qq.com/smartsheet/s3_target"):
            self.cli.create_from_template(REF["docid"], "反馈", "客户乙")

    def test_cli_partial_create_error_only_shows_clean_recovery_url(self):
        result = Mock(returncode=1, stdout=json.dumps({"error": {"code": -1, "message":
            "文档已创建（url: https://doc.weixin.qq.com/smartsheet/s3_target?scode=secret），初始化失败"}}))
        cli = ManualTransport(command=["wecom-cli"], interval=0)
        with patch("subprocess.run", return_value=result), self.assertRaises(CliError) as exc:
            cli._run(["smartsheet", "create"], {}, write=True)
        self.assertIn("https://doc.weixin.qq.com/smartsheet/s3_target", str(exc.exception))
        self.assertNotIn("secret", str(exc.exception))

    def test_default_sheet_template_is_renamed_after_creation(self):
        self.cli.fields = Mock(return_value=[TEXT])
        created = {"docid": "s3_target", "sheets": [{"id": "new", "type": "smartsheet", "title": "临时"}], "title": "乙"}
        renamed = {**created, "sheets": [{**created["sheets"][0], "title": "智能表1"}]}
        def create_or_rename(args, body, **kwargs):
            if args[1] == "create":
                self.assertNotEqual(body["sheet_title"], "智能表1")
                created["sheets"][0]["title"] = body["sheet_title"]
                return {"docid": "s3_target"}
            self.assertEqual(body, {"docid": "s3_target", "sheet_id": "new", "new_sheet_title": "智能表1"})
            return {}
        self.cli.inspect_document = Mock(side_effect=[created, renamed])
        self.cli._run = Mock(side_effect=create_or_rename)
        self.assertEqual(self.cli.create_from_template(REF["docid"], "智能表1", "乙")["sheet_id"], "new")

    def test_intermittent_reads_retry_once_and_writes_are_never_retried(self):
        transient = Mock(returncode=1, stdout='{"errcode":640211}')
        okay = Mock(returncode=0, stdout='{"errcode":0}')
        cli = ManualTransport(command=["wecom-cli"], interval=0)
        with patch("time.sleep"), patch("subprocess.run", side_effect=[transient, okay]) as run:
            self.assertEqual(cli._run(["smartsheet", "get"], {})["errcode"], 0)
            self.assertEqual(run.call_count, 2)
        with patch("time.sleep"), patch("subprocess.run", return_value=transient) as run, self.assertRaises(CliError):
            cli._run(["smartsheet", "records", "add"], {}, write=True)
        self.assertEqual(run.call_count, 1)

    def test_image_signature_checks_pixels_and_name(self):
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("当前环境未安装图片同步依赖 Pillow")
        img = Image.new("RGB", (3, 3), "red")
        a, b = io.BytesIO(), io.BytesIO()
        img.save(a, "PNG", compress_level=0)
        img.save(b, "PNG", compress_level=9)
        self.cli._media_bytes = Mock(side_effect=[a.getvalue(), b.getvalue()])
        field = {"field_type": "image", "field_title": "截图"}
        sa = self.cli.signature(field, [{"title": "图.png", "imageUrl": "left"}])
        sb = self.cli.signature(field, [{"title": "图.png", "imageUrl": "right"}])
        self.assertEqual(sa, sb)


if __name__ == "__main__":
    unittest.main()
