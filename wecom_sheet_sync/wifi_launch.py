"""Start the create-only portal on the Windows host's selected Wi-Fi address."""
from __future__ import annotations

import json
import secrets
import sqlite3
import subprocess
import sys

from .team_lan import make_lan_server, parse_lan_interface
from .team_launch import ensure_customer_template, production_workspace


WIFI_PORT = 8893
WIFI_ADDRESSES = """
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$addresses = foreach ($adapter in Get-NetAdapter -Physical) {
    if ($adapter.Status -ne 'Up' -or $adapter.InterfaceType -ne 71) { continue }
    foreach ($address in Get-NetIPAddress -InterfaceIndex $adapter.ifIndex -AddressFamily IPv4 -ErrorAction SilentlyContinue) {
        if ($address.AddressState -eq 'Preferred') {
            [pscustomobject]@{ alias = $adapter.Name; cidr = "$($address.IPAddress)/$($address.PrefixLength)" }
        }
    }
}
ConvertTo-Json -InputObject @($addresses) -Compress
"""


def wifi_addresses():
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", WIFI_ADDRESSES],
        capture_output=True, encoding="utf-8-sig", errors="replace", timeout=30,
    )
    if result.returncode:
        raise ValueError("无法读取 Windows 无线网卡状态，请检查电脑是否连接公司 Wi-Fi。")
    addresses = []
    for row in json.loads(result.stdout):
        try:
            interface = parse_lan_interface(row["cidr"])
        except ValueError:
            continue
        addresses.append((row["alias"], interface))
    return addresses


def select_wifi(addresses):
    if not addresses:
        raise ValueError("没有找到已连接且使用内网 IPv4 地址的无线网卡。请连接公司 Wi-Fi 后再启动。")
    if len(addresses) == 1:
        return addresses[0]
    print("请选择与同事连接同一公司网络的 Wi-Fi 地址：")
    for i, (alias, interface) in enumerate(addresses, 1):
        print(f"{i}. {alias}  {interface}")
    choice = input("输入序号：").strip()
    if not choice.isascii() or not choice.isdigit() or not 1 <= int(choice) <= len(addresses):
        raise ValueError("请输入列表中的网卡序号。")
    return addresses[int(choice) - 1]


def run():
    store, target = production_workspace()
    alias, interface = select_wifi(wifi_addresses())
    print(f"正式 B 总表为「{target['name']}」。同事创建的客户表将自动关联到这张总表。")
    ensure_customer_template(store)
    code = secrets.token_urlsafe(18)
    with make_lan_server(store.path, WIFI_PORT, interface=interface, access_code=code, target_id=target["docid"]) as server:
        print(f"无线网卡：{alias}  ·  允许访问的子网：{interface.network}")
        print(f"同事建表地址：http://{interface.ip}:{server.server_port}/")
        print(f"本次访问码：{code}", flush=True)
        print("请将地址和访问码发给需要建表的同事。共享期间保持此窗口开启，按 Ctrl+C 停止。")
        server.serve_forever()


def main():
    try:
        run()
    except KeyboardInterrupt:
        return 0
    except (EOFError, OSError, ValueError, sqlite3.Error, subprocess.TimeoutExpired) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
