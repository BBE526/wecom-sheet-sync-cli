from contextlib import redirect_stdout
from io import StringIO
from ipaddress import IPv4Interface
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import MagicMock, patch

from wecom_sheet_sync import wifi_launch


class WifiLauncherTests(unittest.TestCase):
    def test_missing_production_workspace_does_not_open_a_listener_or_fall_back(self):
        with (TemporaryDirectory() as folder, patch.dict(os.environ, LOCALAPPDATA=folder),
              patch.object(wifi_launch, "make_lan_server") as serve, self.assertRaisesRegex(ValueError, "正式工作台")):
            wifi_launch.run()
        serve.assert_not_called()

    def test_read_wifi_candidates_discards_link_local_and_public_addresses(self):
        example = '[{"alias":"Wi-Fi","cidr":"169.254.1.10/16"},{"alias":"Wi-Fi","cidr":"10.8.1.2/22"},{"alias":"Wi-Fi","cidr":"8.8.8.8/24"}]'
        with patch.object(wifi_launch.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, stdout=example)):
            addresses = wifi_launch.wifi_addresses()
        self.assertEqual(wifi_launch.select_wifi(addresses), ("Wi-Fi", IPv4Interface("10.8.1.2/22")))
        with self.assertRaisesRegex(ValueError, "没有找到"):
            wifi_launch.select_wifi([])

    def test_operator_selects_between_multiple_interfaces(self):
        choices = [("Office", IPv4Interface("10.0.0.1/24")), ("Other", IPv4Interface("192.168.1.5/24"))]
        with redirect_stdout(StringIO()), patch("builtins.input", return_value="2"):
            self.assertEqual(wifi_launch.select_wifi(choices), choices[1])
        with redirect_stdout(StringIO()), patch("builtins.input", return_value="0"), self.assertRaises(ValueError):
            wifi_launch.select_wifi(choices)

    def test_only_fixed_creation_server_is_bound_and_code_rotates(self):
        store = MagicMock(path=Path("sample.sqlite3"))
        interface = IPv4Interface("192.168.12.25/24")
        with (patch.object(wifi_launch, "production_workspace", return_value=(store, {"docid": "fixed-b", "name": "总表"})),
              patch.object(wifi_launch, "wifi_addresses", return_value=[("Wi-Fi", interface)]),
              patch.object(wifi_launch, "ensure_customer_template") as template,
              patch.object(wifi_launch, "make_lan_server") as factory):
            server = factory.return_value.__enter__.return_value
            server.server_port = 8893
            for _ in range(2):
                out = StringIO()
                with redirect_stdout(out):
                    wifi_launch.run()
                self.assertIn("http://192.168.12.25:8893/", out.getvalue())
            template.assert_called_with(store)
            calls = factory.call_args_list
            self.assertNotEqual(calls[0].kwargs["access_code"], calls[1].kwargs["access_code"])
            self.assertEqual(factory.call_args.args, (store.path, 8893))
            self.assertEqual(factory.call_args.kwargs["interface"], interface)
            self.assertEqual(factory.call_args.kwargs["target_id"], "fixed-b")
            self.assertEqual(server.serve_forever.call_count, 2)
