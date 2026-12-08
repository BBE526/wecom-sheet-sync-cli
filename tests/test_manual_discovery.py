import unittest
from unittest.mock import Mock

from wecom_sheet_sync.manual_transport import CliError, ManualTransport


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.cli = ManualTransport()
        self.cli._run = Mock()

    def test_browse_files_by_type_preserves_share_and_document_identity(self):
        sheet = {
            "type": "smartsheet", "id": "disk_private_file", "docid": "s3_alpha",
            "file_name": "甲公司", "doc_url": "https://doc.weixin.qq.com/smartsheet/s3_alpha?scode=abc&tab=unselected",
        }
        self.cli._run.return_value = {
            "files": [sheet, sheet, {"type": "sheet", "file_name": "普通表格"}], "files_count": 3,
            "has_more": True, "next_cursor": "upstream.cursor",
        }
        self.assertEqual(self.cli.search_documents(" "), {
            "items": [{"docid": "s3_alpha", "title": "甲公司",
                       "url": "https://doc.weixin.qq.com/smartsheet/s3_alpha?scode=abc"}],
            "next_cursor": "upstream.cursor",
        })
        command, body = self.cli._run.call_args.args
        self.assertEqual(command, ["disk", "files", "search"])
        self.assertEqual(body["file_types"], ["smartsheet"])
        self.assertNotIn("keywords", body)
        self.assertNotIn("cursor", body)

    def test_title_search_forwards_exact_query_and_page_cursor(self):
        self.cli._run.return_value = {
            "docs": [{"doc_type": "smartsheet", "docid": "s3_beta", "doc_name": "客户 B",
                      "url": "https://elsewhere.invalid/smartsheet/s3_beta?scode=wrong"}],
            "has_more": False, "next_cursor": "ignored",
        }
        first = self.cli.search_documents(" 客户 B ", "second-page")
        command, body = self.cli._run.call_args.args
        self.assertEqual(command, ["doc", "search"])
        self.assertEqual(body, {"keywords":["客户 B"], "doc_types":["smartsheet"], "search_scope":"title",
                                "limit":50, "cursor":"second-page"})
        self.assertIsNone(first["next_cursor"])
        self.assertEqual(first["items"][0]["url"], "https://doc.weixin.qq.com/smartsheet/s3_beta")

    def test_mismatched_doc_link_cannot_change_selected_document(self):
        self.cli._run.return_value = {"docs": [
            {"doc_type":"smartsheet", "docid":"s3_true", "doc_name":"甲",
             "url":"https://doc.weixin.qq.com/smartsheet/s3_wrong?scode=other"}
        ]}
        self.assertEqual(self.cli.search_documents("甲")["items"][0]["url"],
                         "https://doc.weixin.qq.com/smartsheet/s3_true")

    def test_omitted_results_for_zero_hits(self):
        self.cli._run.return_value = {"errcode":0, "errmsg":"ok"}
        self.assertEqual(self.cli.search_documents("不存在"), {"items":[], "next_cursor":None})

    def test_invalid_results_or_stuck_cursor_are_reported(self):
        for response in [
            {"files":[], "files_count":4}, {"files":{}, "has_more":False},
            {"files":[], "has_more":True, "next_cursor":"current"},
            {"files":[], "has_more":True}, {"files":[], "warning":"partial"},
            {"files":[{"type":"smartsheet", "id":"only_file_id", "file_name":"甲"}]},
        ]:
            with self.subTest(response=response), self.assertRaises(CliError):
                self.cli._run.return_value = response
                self.cli.search_documents("", "current")

    def test_invalid_user_input_does_not_run_cli(self):
        for query, cursor in [(None,None), ("x"*257,None), ("",{}), ("","x"*4097)]:
            with self.assertRaises(CliError):
                self.cli.search_documents(query, cursor)
        self.cli._run.assert_not_called()
