"""Interactive Windows launcher for a restricted team portal on Tailscale Serve."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
from threading import Thread

from .manual_app import ManualApp
from .manual_store import ManualStore
from .manual_transport import cli_command
from .shared_admin import login_set
from .team_portal import make_server


PRIVATE_HTTPS_PORT = 8444
BACKEND_PORT = 8892


def emails(text):
    return sorted(login_set(word for word in re.split(r"[,，;；\s]+", text) if word))


def port_configured(config, port):
    """A foreground or background Serve rule may already own the HTTPS port."""
    if config is None:
        return False
    if not isinstance(config, dict):
        raise ValueError("无法读取 Tailscale 的现有端口配置。")
    if str(port) in (config.get("TCP") or {}):
        return True
    if any(str(host).endswith(f":{port}") for host in (config.get("Web") or {})):
        return True
    return any(port_configured(section, port) for section in (config.get("Foreground") or {}).values())


def tailscale_binary():
    available = shutil.which("tailscale")
    installed = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Tailscale" / "tailscale.exe"
    if available:
        return available
    if installed.is_file():
        return str(installed)
    raise ValueError("请先让本机和同事的设备加入公司允许的 Tailscale 网络，再启动同事入口。")


def tailscale_status(binary, *args):
    result = subprocess.run([binary, *args, "--json"], capture_output=True, encoding="utf-8", timeout=20)
    if result.returncode:
        raise ValueError("无法读取 Tailscale 状态，请先打开 Tailscale 并登录公司网络。")
    return json.loads(result.stdout)


def production_workspace():
    directory = Path(os.environ["LOCALAPPDATA"]) / "WeComSheetSync" / "production"
    db = directory / "workspace.sqlite3"
    if not db.is_file():
        raise ValueError("请先打开正式工作台，接入要给同事使用的 B 总表，再运行此入口。")
    os.environ["WECOM_CLI_CONFIG_DIR"] = str(directory / "wecom")
    os.environ.pop("WECOM_CLI_ACCESS_TOKEN", None)
    store = ManualStore(db)
    target = store.setting("target")
    if not target:
        raise ValueError("请先在正式工作台接入 B 总表，再启动同事入口。")
    auth = subprocess.run([*cli_command(), "auth", "show", "--status"], capture_output=True, text=True, timeout=20)
    if auth.returncode or auth.stdout.strip() != "authorized":
        raise ValueError("正式企业微信尚未完成授权，请先在正式工作台扫码。")
    return store, target


def ensure_customer_template(store):
    if store.setting("customer_template"):
        return
    url = input("首次建表需要固定模板，请粘贴正式 A 模板的数据子表链接（含两条预置信息）： ").strip()
    if not url:
        raise ValueError("尚未指定建表模板，本次未启动共享。")
    print(ManualApp(store).pin_customer_template(url))


def run():
    store, target = production_workspace()

    binary = tailscale_binary()
    state = tailscale_status(binary, "status") or {}
    host = (state.get("Self") or {}).get("DNSName", "").rstrip(".")
    if state.get("BackendState") != "Running" or not host:
        raise ValueError("Tailscale 尚未连接，请登录公司的 Tailscale 网络。")
    if port_configured(tailscale_status(binary, "serve", "status"), PRIVATE_HTTPS_PORT):
        raise ValueError(f"Tailscale 的 HTTPS {PRIVATE_HTTPS_PORT} 端口已有服务。请先确认现有入口，本次启动已取消。")
    origin = f"https://{host}:{PRIVATE_HTTPS_PORT}"
    print(f"同事使用的 B 总表为「{target['name']}」。如需使用另一张，请关闭此窗口，在正式工作台选好后重新启动。")
    print("输入同事的 Tailscale 登录邮箱，多个邮箱用逗号分开。没有人需要某项权限时直接按回车。")
    creators = emails(input("谁可以新建客户表？ "))
    viewers = emails(input("谁可以查看未处理反馈？ "))
    if not creators and not viewers:
        raise ValueError("没有填写操作人，本次未启动共享。")
    if creators:
        ensure_customer_template(store)
    with make_server(store.path, BACKEND_PORT, origin=origin, creators=creators, viewers=viewers, target_id=target["docid"]) as server:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            print(f"Tailscale 显示服务已就绪后，将这个链接发给同事：{origin}", flush=True)
            print("共享期间保持窗口开启，按 Ctrl+C 停止。")
            return subprocess.call([binary, "serve", f"--https={PRIVATE_HTTPS_PORT}", f"http://127.0.0.1:{BACKEND_PORT}"])
        finally:
            server.shutdown()
            worker.join()


def main():
    try:
        return run()
    except KeyboardInterrupt:
        return 0
    except (EOFError, OSError, ValueError, sqlite3.Error, subprocess.TimeoutExpired) as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
