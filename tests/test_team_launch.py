import os
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import MagicMock, patch

from wecom_sheet_sync import team_launch
from wecom_sheet_sync.manual_store import ManualStore


class TeamLauncherTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name) / "WeComSheetSync" / "production"
        self.db = self.directory / "workspace.sqlite3"
        env = patch.dict(os.environ, LOCALAPPDATA=temp.name, WECOM_CLI_ACCESS_TOKEN="unused")
        env.start()
        self.addCleanup(env.stop)

    def test_unconfigured_production_does_not_create_database(self):
        with self.assertRaisesRegex(ValueError, "正式工作台"):
            team_launch.run()
        self.assertFalse(self.db.exists())

    def test_existing_foreground_or_background_rules_are_recognized(self):
        for config in ({"TCP": {"8444": {}}}, {"Web": {"host.example:8444": {}}},
                       {"Foreground": {"session": {"TCP": {"8444": {}}}}}):
            self.assertTrue(team_launch.port_configured(config, 8444))
        for config in (None, {}, {"TCP": {"8443": {}}}):
            self.assertFalse(team_launch.port_configured(config, 8444))

    def test_email_lists(self):
        self.assertEqual(team_launch.emails("A@example.com，a@example.com ; b@example.org"), ["a@example.com", "b@example.org"])
        self.assertEqual(team_launch.emails(""), [])
        with self.assertRaises(ValueError):
            team_launch.emails("*")

    def launch(self, answers, serve_config=None):
        ManualStore(self.db).add_target({"docid": "fixed-b", "name": "示例总表", "sheet_id": "main"})
        auth = subprocess.CompletedProcess([], 0, stdout="authorized\n")
        state = {"BackendState": "Running", "Self": {"DNSName": "sample.example.ts.net."}}
        self.server_factory = MagicMock()
        self.proxy = MagicMock(return_value=0)
        with (patch.object(team_launch, "cli_command", return_value=["wecom-cli"]),
              patch.object(team_launch.subprocess, "run", return_value=auth),
              patch.object(team_launch, "tailscale_binary", return_value="tailscale"),
              patch.object(team_launch, "tailscale_status", side_effect=[state, serve_config]),
              patch.object(team_launch, "make_server", self.server_factory),
              patch.object(team_launch.subprocess, "call", self.proxy),
              patch("builtins.input", side_effect=answers),
              redirect_stdout(StringIO())):
            return team_launch.run()

    def test_viewer_only_skips_template_and_shares_fixed_production_workspace(self):
        self.assertEqual(self.launch(["", "read@example.org"]), 0)
        self.server_factory.assert_called_once_with(self.db, 8892, origin="https://sample.example.ts.net:8444",
                                                    creators=[], viewers=["read@example.org"], target_id="fixed-b")
        self.proxy.assert_called_once_with(["tailscale", "serve", "--https=8444", "http://127.0.0.1:8892"])
        self.server_factory.return_value.__enter__.return_value.shutdown.assert_called_once()
        self.assertEqual(os.environ["WECOM_CLI_CONFIG_DIR"], str(self.directory / "wecom"))
        self.assertNotIn("WECOM_CLI_ACCESS_TOKEN", os.environ)

    def test_conflict_or_empty_lists_never_start_proxy(self):
        for answers, config, message in (([], {"TCP": {"8444": {}}}, "已有服务"), (["", ""], None, "没有填写")):
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                self.launch(answers, config)
            self.proxy.assert_not_called()
            self.server_factory.assert_not_called()

    def test_creator_first_launch_pins_template_before_sharing(self):
        with patch.object(team_launch.ManualApp, "pin_customer_template") as pin:
            self.launch(["create@example.org", "read@example.org", "template-link"])
        pin.assert_called_once_with("template-link")
        kwargs = self.server_factory.call_args.kwargs
        self.assertEqual(kwargs["creators"], ["create@example.org"])
        self.assertEqual(kwargs["viewers"], ["read@example.org"])
