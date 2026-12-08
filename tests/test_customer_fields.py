import copy
import unittest
from unittest.mock import Mock

from wecom_sheet_sync.constants import CREATOR_TITLE, FEEDBACK_DATE_TITLE, PRIORITY_TITLE, STATUS_TITLE, TOPIC_TITLE
from wecom_sheet_sync.manual_transport import CliError, ManualTransport, customer_fields


def select(title, options):
    return {
        "field_title": title, "field_type": "single_select",
        "property_single_select": {"is_quick_add": False, "options": [
            {"text": label, "style": style, "id": str(i)} for i, (label, style) in enumerate(options)
        ]},
    }


def source_schema():
    return [
        {"field_title": "说明", "field_type": "text"},
        {"field_title": FEEDBACK_DATE_TITLE, "field_type": "date_time",
         "property_date_time": {"format": "yyyy-mm-dd hh:mm", "auto_fill": False}},
        select(PRIORITY_TITLE, [("一般", 24), ("低", 13), ("高", 18)]),
        select(TOPIC_TITLE, [("BUG", 18), ("需求", 25), ("其他", 7)]),
        select(STATUS_TITLE, [("未处理", 17), ("已有功能", 25)]),
        {"field_title": CREATOR_TITLE, "field_type": "user", "property_user": {"is_multiple": True}},
    ]


class CustomerFieldsTests(unittest.TestCase):
    def test_preserves_column_order_and_dropdown_colors_and_enables_native_metadata(self):
        source = source_schema()
        original = copy.deepcopy(source)
        fields = customer_fields(source)
        self.assertEqual(source, original)
        self.assertEqual([f["field_title"] for f in fields], [f["field_title"] for f in original])
        self.assertEqual(fields[1]["property_date_time"], {"format": "yyyy-mm-dd hh:mm", "auto_fill": True})
        self.assertEqual(fields[-1], {"field_title": CREATOR_TITLE, "field_type": "created_user"})
        for new, old in zip(fields[2:5], original[2:5]):
            self.assertEqual(new["property_single_select"], {
                "is_quick_add": False, "options": [
                    {"text": o["text"], "style": o["style"]} for o in old["property_single_select"]["options"]
                ]})

    def test_requires_unambiguous_columns_and_default_options_before_any_remote_write(self):
        source = source_schema()
        broken_options = copy.deepcopy(source)
        broken_options[4]["property_single_select"]["options"][1]["text"] = "未处理"
        for invalid in (source[:-1], source + [source[-1]], broken_options):
            with self.subTest(invalid=invalid):
                tr = ManualTransport()
                tr.fields, tr._run = Mock(return_value=invalid), Mock()
                with self.assertRaises(CliError):
                    tr.create_from_template("sourceFile", "客户反馈", "客户甲", customer_defaults=True)
                tr._run.assert_not_called()

    def test_recovery_verifies_the_original_child_and_options_without_another_create(self):
        source = source_schema()
        expected = customer_fields(source)
        state = {"docid": "targetFile", "initial_sheet_title": "模板初始化-123"}
        sheet = {"id": "child", "title": "客户反馈", "type": "smartsheet"}
        doc = {"docid": "targetFile", "title": "客户甲", "sheets": [sheet]}
        for wrong_colors in (False, True):
            with self.subTest(wrong_colors=wrong_colors):
                tr = ManualTransport()
                observed = copy.deepcopy(expected)
                if wrong_colors:
                    observed[2]["property_single_select"]["options"][0]["style"] = 1
                tr.fields = Mock(side_effect=[source, observed])
                tr.inspect_document = Mock(return_value=doc)
                tr._run, on_sending, on_created = Mock(), Mock(), Mock()
                def resume():
                    return tr.create_from_template("sourceFile", "客户反馈", "客户甲", customer_defaults=True,
                                                   resume=state, on_sending=on_sending, on_created=on_created)
                if wrong_colors:
                    with self.assertRaisesRegex(CliError, "同一企业名称重试"):
                        resume()
                else:
                    self.assertEqual(resume()["sheet_id"], sheet["id"])
                tr._run.assert_not_called()
                on_sending.assert_not_called()
                on_created.assert_not_called()

    def test_never_resumes_into_the_template_or_renames_ambiguous_children(self):
        tr = ManualTransport()
        tr.fields = Mock(return_value=source_schema())
        tr.inspect_document = Mock()
        tr._run = Mock()
        marker = "模板初始化-123"
        with self.assertRaisesRegex(CliError, "来源模板相同"):
            tr.create_from_template("sourceFile", "客户反馈", "客户甲", customer_defaults=True,
                                    resume={"docid": "sourceFile", "initial_sheet_title": marker})
        tr.inspect_document.assert_not_called()
        tr.inspect_document.return_value = {"docid": "targetFile", "title": "客户甲", "sheets": [
            {"id": "a", "title": marker, "type": "smartsheet"}, {"id": "b", "title": "客户反馈", "type": "smartsheet"},
        ]}
        with self.assertRaisesRegex(CliError, "同一企业名称重试"):
            tr.create_from_template("sourceFile", "客户反馈", "客户甲", customer_defaults=True,
                                    resume={"docid": "targetFile", "initial_sheet_title": marker})
        tr._run.assert_not_called()
