from datetime import datetime, timezone
import unittest

from wecom_sheet_sync.constants import CREATOR_TITLE, DESCRIPTION_TITLE, FEEDBACK_DATE_TITLE, PRIORITY_TITLE, STATUS_TITLE
from wecom_sheet_sync.manual_pending import read_pending_table
from wecom_sheet_sync.manual_transport import ManualTransport


class SheetReader(ManualTransport):
    def __init__(self):
        super().__init__()
        self.columns = {STATUS_TITLE:"single_select", FEEDBACK_DATE_TITLE:"date_time", DESCRIPTION_TITLE:"text",
                        CREATOR_TITLE:"created_user", PRIORITY_TITLE:"single_select", "截图":"attachment"}
        self.records = []
        self.reads = []

    def _pages(self, ref, title, resource, limit):
        assert ref["docid"] == "client"
        self.reads.append(resource)
        if resource == "fields":
            return [{"field_title":name, "field_type":kind} for name,kind in self.columns.items()]
        assert resource == "records"
        return self.records

    def record(self, rid, values, **metadata):
        self.records.append(dict(record_id=rid, values=values, **metadata))


class PendingTableTests(unittest.TestCase):
    def setUp(self):
        self.sheet = SheetReader()

    def read(self, excluded=()):
        return read_pending_table(self.sheet, {"a":{"docid":"client"}, "b":{"docid":"master"}}, set(excluded),
                                  lambda row: row.get(DESCRIPTION_TITLE) == "填写示例")

    def test_counts_feedback_including_attachments_and_undated_while_excluding_placeholders(self):
        self.sheet.record("submitted", {DESCRIPTION_TITLE:"改善显示", STATUS_TITLE:[{"text":"未处理"}],
                                        FEEDBACK_DATE_TITLE:"2026-12-08 00:01:00"})
        self.sheet.record("open", {"截图":[{"fileid":"photo"}], STATUS_TITLE:[], FEEDBACK_DATE_TITLE:"2026-12-08"})
        self.sheet.record("undated", {DESCRIPTION_TITLE:"未填日期"}, create_time="2026-12-08 00:02:00")
        self.sheet.record("completed", {DESCRIPTION_TITLE:"已完成", STATUS_TITLE:[{"text":"已完成/待升级"}]})
        self.sheet.record("seed-text", {DESCRIPTION_TITLE:"填写示例"})
        self.sheet.record("seed-id", {DESCRIPTION_TITLE:"被修改的模板行"})
        self.sheet.record("ignored", {DESCRIPTION_TITLE:"已忽略问题"})
        self.sheet.record("placeholder", {FEEDBACK_DATE_TITLE:"2026-12-07", PRIORITY_TITLE:[{"text":"一般"}],
                                          STATUS_TITLE:[{"text":"未处理"}]}, creator_name="建表人")
        self.sheet.record("empty", {})
        self.assertEqual(self.read(["ignored","seed-id"]), [
            {"date":"2026-12-08","unhandled":1,"blank":1},
            {"date":None,"unhandled":0,"blank":1}])
        self.assertEqual(self.sheet.reads, ["fields","records"])

    def test_day_boundaries_and_system_creation_date(self):
        self.sheet.columns[FEEDBACK_DATE_TITLE] = "created_time"
        values = {DESCRIPTION_TITLE:"反馈"}
        self.sheet.record("first", values, create_time="2026-12-07T15:59:59Z")
        self.sheet.record("second", values, create_time="2026-12-07T16:00:00Z")
        ms = int(datetime(2026,12,7,16,0,tzinfo=timezone.utc).timestamp()) * 1000
        self.sheet.record("third", values, create_time=ms)
        self.sheet.record("fourth", values, create_time=str(ms // 1000))
        self.assertEqual(self.read(), [{"date":"2026-12-08","unhandled":0,"blank":3},
                                       {"date":"2026-12-07","unhandled":0,"blank":1}])

    def test_old_text_fields_and_processed_row_with_an_invalid_date(self):
        self.sheet.columns.update({STATUS_TITLE:"text", FEEDBACK_DATE_TITLE:"text"})
        self.sheet.record("one", {DESCRIPTION_TITLE:"A", STATUS_TITLE:[{"text":"未处理"}],
                                  FEEDBACK_DATE_TITLE:[{"text":"2026/12/07 23:59:00"}]})
        self.sheet.record("two", {DESCRIPTION_TITLE:"B", STATUS_TITLE:"  ", FEEDBACK_DATE_TITLE:"2026-12-08"})
        self.sheet.record("three", {DESCRIPTION_TITLE:"C", STATUS_TITLE:"待规划", FEEDBACK_DATE_TITLE:"日期异常"})
        self.assertEqual(self.read(), [{"date":"2026-12-08","unhandled":0,"blank":1},
                                       {"date":"2026-12-07","unhandled":1,"blank":0}])

    def test_missing_schema_and_unreadable_pending_cells_are_not_counted_as_zero(self):
        self.sheet.record("invalid", {DESCRIPTION_TITLE:"反馈", FEEDBACK_DATE_TITLE:"错误日期"})
        with self.assertRaisesRegex(ValueError, "反馈日期"):
            self.read()
        self.sheet.records[0]["values"][STATUS_TITLE] = [{"id":"unknown"}]
        with self.assertRaisesRegex(ValueError, "状态"):
            self.read()
        for name in (STATUS_TITLE, FEEDBACK_DATE_TITLE):
            with self.subTest(name=name):
                original = self.sheet.columns[name]
                self.sheet.columns[name] = "checkbox"
                with self.assertRaisesRegex(ValueError, f"「{name}」列类型"):
                    self.read()
                self.sheet.columns[name] = original
        del self.sheet.columns[STATUS_TITLE]
        with self.assertRaisesRegex(ValueError, "缺少「状态」"):
            self.read()

    def test_old_sheet_without_date_column_counts_undated(self):
        del self.sheet.columns[FEEDBACK_DATE_TITLE]
        self.sheet.record("a", {DESCRIPTION_TITLE:"历史反馈"}, create_time="2026-12-07T16:00:00Z")
        self.assertEqual(self.read(), [{"date":None,"unhandled":0,"blank":1}])
