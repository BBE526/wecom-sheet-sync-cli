"""Share the management UI via an authenticated Tailscale Serve HTTPS proxy."""
from __future__ import annotations

import argparse
from contextlib import closing
from http.server import ThreadingHTTPServer
from pathlib import Path
import re
from urllib.parse import urlsplit

from .manual import DEFAULT_DB, handler
from .manual_app import ManualApp
from .manual_store import BusyError, ManualStore


def https_origin(value):
    try:
        url = urlsplit(value)
        port = url.port
    except ValueError:
        raise ValueError("请输入 Tailscale Serve 的完整 HTTPS 地址。") from None
    host = url.hostname or ""
    if (url.scheme != "https" or not host.endswith(".ts.net") or
            not re.fullmatch(r"[a-z0-9.-]+",host) or ".." in host or
            url.username is not None or url.password is not None or
            url.path not in ("","/") or url.query or url.fragment or port == 0):
        raise ValueError("请输入 Tailscale Serve 提供的 HTTPS 根地址，可包含端口。")
    return "https://" + host + (f":{port}" if port not in (None,443) else "")


def login_set(values):
    logins = {login.strip().casefold() for login in values}
    if any(not re.fullmatch(r"[^\s@*,]+@[^\s@*,]+", login) for login in logins):
        raise ValueError("请为每个操作人提供一个完整的 Tailscale 登录邮箱。")
    return logins


def proxy_login(request, origin):
    # The backend is bound to loopback. Tailscale Serve replaces the identity
    # headers for authenticated tailnet traffic before forwarding the request.
    authority = urlsplit(origin).netloc
    allowed_hosts = {authority} if ":" in authority else {authority, authority + ":443"}
    host = request.headers.get_all("Host", [])
    login = request.headers.get_all("Tailscale-User-Login", [])
    origins = request.headers.get_all("Origin", [])
    if (request.client_address[0] != "127.0.0.1" or
            request.headers.get_all("X-Forwarded-Proto") != ["https"] or
            request.headers.get_all("Tailscale-Funnel-Request") or
            len(host) != 1 or host[0].lower() not in allowed_hosts or len(login) != 1 or
            (origins != [origin] if request.command == "POST" else origins not in ([], [origin]))):
        return None
    return login[0].casefold()


def shared_handler(app, origin, operators):
    origin = https_origin(origin)
    logins = login_set(operators)
    if not logins:
        raise ValueError("请为每个操作人提供一个完整的 Tailscale 登录邮箱。")

    class SharedHandler(handler(app)):
        access_denied = "请用获准的 Tailscale 账号从配置的 HTTPS 工作台地址访问。"

        def local(self):
            return proxy_login(self, origin) in logins

        def health(self):
            return {"app":"wecom-shared-admin"}

    return SharedHandler


def main(argv=None):
    parser = argparse.ArgumentParser(description="通过 Tailscale Serve 共享完整管理工作台")
    parser.add_argument("--db",type=Path,default=DEFAULT_DB,help="与本机工作台相同的 SQLite 文件")
    parser.add_argument("--origin",required=True,help="同事浏览器访问的 HTTPS 地址，例如 https://host.team.ts.net:8443")
    parser.add_argument("--operator",action="append",required=True,help="允许管理的 Tailscale 登录邮箱，每人重复一次")
    parser.add_argument("--port",type=int,default=8890,help="本机代理后端端口")
    args = parser.parse_args(argv)
    try:
        origin = https_origin(args.origin)
        if not 1 <= args.port <= 65535:
            raise ValueError("本机端口应在 1 至 65535 之间。")
        app = ManualApp(ManualStore(args.db))
        with ThreadingHTTPServer(("127.0.0.1",args.port),shared_handler(app,origin,args.operator)) as server:
            try:
                with closing(app.store.acquire()):
                    app.store.recover_jobs()
            except BusyError:
                pass
            print(f"共享管理后台已在 127.0.0.1:{args.port} 就绪，配置 Tailscale Serve 后从 {origin} 访问。",flush=True)
            server.serve_forever()
    except KeyboardInterrupt:
        return 0
    except (OSError,ValueError) as exc:
        parser.exit(1,f"{exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
