from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from wecom_sheet_sync.constants import CREATOR_TITLE, DESCRIPTION_TITLE, PRIORITY_TITLE, STATUS_TITLE, TOPIC_TITLE
from wecom_sheet_sync.customer_creation import create_customer
from wecom_sheet_sync.manual_store import ManualStore
from wecom_sheet_sync.manual_transport import CliError, ManualTransport


TEMPLATE = dict(docid="sourceFile", sheet_id="sourceTab", sheet_title="客户反馈", name="模板")
POLICY = {**TEMPLATE, "seeds": [dict(id="a", description="提示", priority="一般"),
                                dict(id="b", description="示例", priority="高")]}


def options(title, labels):
    return dict(field_title=title, field_type="single_select", property_single_select={
        "options": [dict(id=title + label, text=label, style=5) for label in labels]})


class CreationTransport(ManualTransport):
    def __init__(self):
        super().__init__()
        self.data = {"a":{DESCRIPTION_TITLE:"提示", PRIORITY_TITLE:[{"text":"一般"}]},
                     "b":{DESCRIPTION_TITLE:"示例", PRIORITY_TITLE:[{"text":"高"}]},
                     "feedback":{DESCRIPTION_TITLE:"常规客户反馈"}}
        self.target = {}
        self.creates = 0
        self.adds = 0
        self.fail_response = False
        self.lose_create = False
        self.doc = {"title":"客户甲", "docid":"createdFile", "sheet_id":"targetTab",
                    "sheets":[{"type":"smartsheet","title":"客户反馈","id":"targetTab"}]}

    def fields(self, ref, sheet_title=None):
        return [dict(field_title=DESCRIPTION_TITLE,field_type="text"),options(PRIORITY_TITLE, ["一般","高"]),
                options(TOPIC_TITLE, ["需求"]), options(STATUS_TITLE, ["未处理"]),
                dict(field_title=CREATOR_TITLE,field_type="created_user" if ref["docid"] != TEMPLATE["docid"] else "user")]

    def rows(self, ref, sheet_title=None):
        return deepcopy(self.data if ref["docid"] == TEMPLATE["docid"] else self.target)

    def create_from_template(self, docid, sheet, title, *, customer_defaults, on_sending, on_created, resume):
        assert docid == TEMPLATE["docid"] and customer_defaults
        if not resume:
            on_sending("随机子表标记")
            self.creates += 1
            if self.lose_create:
                self.lose_create = False
                raise CliError("超时",uncertain=True)
            on_created(self.doc["docid"], "随机子表标记")
        else:
            assert resume["docid"] == self.doc["docid"]
        return self.doc

    def inspect_document(self, docid):
        if docid == "otherFile":
            return {**self.doc,"docid":docid}
        return {**self.doc,"sheets":[{"type":"smartsheet","title":"随机子表标记","id":"targetTab"}]}

    def search_documents(self, query, cursor=None):
        return {"items":[{"docid":"otherFile","title":"客户甲"},{"docid":self.doc["docid"],"title":"客户甲"}],
                "next_cursor":None}

    def add(self, ref, payload):
        assert ref["docid"] == self.doc["docid"]
        self.adds += 1
        rid = str(self.adds)
        self.target[rid] = {**deepcopy(payload),CREATOR_TITLE: [{"userId":"server-generated"}]}
        if self.fail_response:
            self.fail_response = False
            raise CliError("超时",uncertain=True)
        return rid


class CustomerCreationTests(unittest.TestCase):
    def setUp(self):
        self.intent = {}
        self.store = Mock()
        self.store.customer_creation.side_effect = lambda title: deepcopy(self.intent.get(title))
        self.store.save_customer_creation.side_effect = lambda title,value: self.intent.update({title:deepcopy(value)})
        self.app = SimpleNamespace(store=self.store)
        self.tr = CreationTransport()

    def make(self):
        return create_customer(self.app, 9, self.tr, "客户甲", TEMPLATE, POLICY)

    def test_copy_two_known_ids_not_live_business_and_bind_only_verified_rows(self):
        self.make()
        self.assertEqual(self.tr.creates,1)
        self.assertEqual([r[DESCRIPTION_TITLE] for r in self.tr.target.values()], ["提示","示例"])
        self.assertEqual(self.tr.target["2"][PRIORITY_TITLE], [{"id":PRIORITY_TITLE+"高","text":"高"}])
        self.assertEqual(self.tr.target["1"][STATUS_TITLE], [])
        self.assertEqual(self.store.complete_customer_creation.call_args.args[2],["1","2"])

    def test_unconfirmed_add_reconciles_observed_row_without_duplicate(self):
        self.tr.fail_response = True
        with self.assertRaisesRegex(CliError,"超时"):
            self.make()
        self.assertEqual(self.intent["客户甲"]["adding"],"a")
        self.store.complete_customer_creation.assert_not_called()
        self.make()
        self.assertEqual((self.tr.creates,self.tr.adds),(1,2))
        self.assertEqual(self.store.complete_customer_creation.call_args.args[2],["1","2"])

    def test_missing_uncertain_add_never_blindly_repeats(self):
        self.tr.fail_response = True
        with self.assertRaises(CliError):
            self.make()
        self.tr.target.clear()
        with self.assertRaisesRegex(ValueError,"待核实"):
            self.make()
        self.assertEqual(self.tr.adds,1)

    def test_ambiguous_or_changed_copy_stops_enrollment(self):
        self.tr.fail_response = True
        with self.assertRaises(CliError):
            self.make()
        self.tr.target["1"][PRIORITY_TITLE] = [{"text":"高"}]
        with self.assertRaisesRegex(ValueError,"读回结果"):
            self.make()
        self.store.complete_customer_creation.assert_not_called()

    def test_missing_or_repurposed_template_row_stops_before_creating(self):
        self.tr.data["a"][DESCRIPTION_TITLE] = "真实客户反馈"
        with self.assertRaisesRegex(ValueError,"预置行|内容"):
            self.make()
        self.assertEqual(self.tr.creates,0)

    def test_lost_create_only_recovers_by_owned_sheet_marker(self):
        self.tr.lose_create = True
        with self.assertRaises(CliError):
            self.make()
        self.make()
        self.assertEqual(self.tr.creates,1)
        self.assertEqual(self.intent["客户甲"]["docid"],"createdFile")

    def test_registration_failure_retries_on_same_document_after_reread(self):
        self.store.complete_customer_creation.side_effect = [OSError("磁盘未就绪"),1]
        with self.assertRaises(OSError):
            self.make()
        self.make()
        self.assertEqual((self.tr.creates,self.tr.adds),(1,2))

    def test_registered_sheet_retains_both_exclusions_after_restart_and_edit(self):
        with TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "registry.sqlite"
            store = ManualStore(db_path)
            store.initialise({"docid":"masterFile"}, TEMPLATE)
            jid = store.new_job("create")
            create_customer(SimpleNamespace(store=store), jid, self.tr, "客户甲", TEMPLATE, POLICY)
            restored = ManualStore(db_path)
            client, = restored.clients()
            job, = restored.jobs()
            self.assertEqual(job["status"], "done")
            self.assertIn("行高 → 高", job["message"])
            self.assertEqual(job["results"], [{"client_title":"客户甲","url":client["a"]["url"]}])
            self.assertIn("tab=targetTab", job["results"][0]["url"])
            self.assertTrue(client["customer_defaults"])
            self.assertEqual(client["a"]["docid"], self.tr.doc["docid"])
            self.assertIsNone(restored.customer_creation("客户甲"))
            self.assertEqual(restored.excluded_sources(client, {"1":{DESCRIPTION_TITLE:"已更正说明"}}), {"1","2"})
