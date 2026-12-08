import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from wecom_sheet_sync.constants import CREATOR_TITLE, DESCRIPTION_TITLE, FEEDBACK_DATE_TITLE, PRIORITY_TITLE, STATUS_TITLE, TOPIC_TITLE
from wecom_sheet_sync.manual_app import ManualApp, sheet_ref
from wecom_sheet_sync.manual_store import ManualStore
from wecom_sheet_sync.manual_transport import ManualTransport


def field(title, kind, labels=()):
    result = {"field_title": title, "field_type": kind}
    if labels:
        result["property_single_select"] = {"options": [{"text": label} for label in labels]}
    return result


class CustomerPolicyTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = ManualStore(Path(directory.name) / "clients.sqlite3")
        self.tr = Mock(spec=ManualTransport)
        self.doc = dict(docid="templateFile", title="客户模板",
                        sheets=[dict(id="child", title="反馈", type="smartsheet")])
        self.template = sheet_ref(self.doc)
        self.store.initialise({**self.template,"docid":"masterFile"}, self.template, self.template)
        self.tr.inspect_document.return_value = self.doc
        self.tr.signature.side_effect = ManualTransport().signature
        self.tr.fields.return_value = [
            field(DESCRIPTION_TITLE, "text"), field(PRIORITY_TITLE, "single_select", ["一般","高"]),
            field(TOPIC_TITLE, "single_select", ["需求"]), field(STATUS_TITLE, "single_select", ["未处理"]),
            field(CREATOR_TITLE, "user"), field(FEEDBACK_DATE_TITLE, "date_time"),
        ]
        self.rows = {
            "x": {DESCRIPTION_TITLE: [{"text":"提示"},{"text":"全文"}], PRIORITY_TITLE: [{"text":"一般"}]},
            "y": {DESCRIPTION_TITLE: "示例全文", PRIORITY_TITLE: [{"text":"高"}]},
        }
        self.tr.rows.return_value = self.rows
        self.app = ManualApp(self.store, lambda: self.tr)

    def test_initial_pin_rejects_business_rows_then_retains_identity_after_growth(self):
        self.rows["business"] = {DESCRIPTION_TITLE:"真实反馈"}
        with self.assertRaisesRegex(ValueError, "恰有两条"):
            self.app.pin_customer_template(self.template["url"])
        self.assertIsNone(self.store.setting("customer_template"))
        del self.rows["business"]
        self.app.pin_customer_template(self.template["url"])
        self.rows["business"] = {DESCRIPTION_TITLE:"真实反馈"}
        self.app.pin_customer_template(self.template["url"])
        self.assertEqual(self.app.state()["template_seed_count"], 2)
        self.assertEqual(self.store.excluded_sources(self.store.client(1), self.rows), {"x","y"})
        del self.rows["x"]
        with self.assertRaisesRegex(ValueError, "保留这两行"):
            self.app.pin_customer_template(self.template["url"])

    def test_external_rows_match_exact_text_in_any_position_and_remain_identified(self):
        self.app.pin_customer_template(self.template["url"])
        other = {**self.template, "docid":"anotherDoc","name":"客户甲"}
        client = self.store.client(self.store.register(other))
        rows = {"x":{DESCRIPTION_TITLE:"提示故障"},"y":{DESCRIPTION_TITLE:"示例全文有误"},
                "z":{DESCRIPTION_TITLE:[{"text":"示例全文"}]}, "t":{DESCRIPTION_TITLE:"提示全文"}}
        self.assertEqual(self.store.excluded_sources(client, rows), {"z","t"})
        rows["z"][DESCRIPTION_TITLE] = "客户修改过的示例"
        self.assertEqual(ManualStore(self.store.path).excluded_sources(client, rows), {"z","t"})
        result = self.app.start("create", {"title":"客户乙","template_client_id":client["id"]}, background=False)
        job = next(j for j in self.store.jobs() if j["id"] == result)
        self.assertEqual(job["status"], "failed")
        self.tr.create_from_template.assert_not_called()

    def test_unfinished_customer_cannot_be_enrolled_as_an_existing_document(self):
        self.store.save_customer_creation("客户甲", {"docid":"pendingDoc"})
        for name, docid in [("客户甲","otherDoc"), ("已改名","pendingDoc")]:
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "按模板建表"):
                self.store.register({**self.template, "docid":docid, "name":name})


if __name__ == "__main__":
    unittest.main()
