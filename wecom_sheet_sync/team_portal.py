"""Serve a fixed B workspace with independent create and pending-report permissions."""
from __future__ import annotations

import argparse
from hashlib import sha256
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import secrets
import sqlite3
from urllib.parse import urlsplit

from .manual import DEFAULT_DB, ROOT
from .manual_app import ManualApp, view_ref
from .manual_store import BusyError, ManualStore, dump
from .manual_transport import ManualTransport
from .shared_admin import https_origin, login_set, proxy_login


ASSETS = {
    "/": ("team.html", "text/html"),
    "/team.js": ("team.js", "text/javascript"),
    "/team.css": ("team.css", "text/css"),
    "/manual.css": ("manual.css", "text/css"),
    "/workbench-pages.css": ("workbench-pages.css", "text/css"),
    "/pending-page.css": ("pending-page.css", "text/css"),
    "/pending-page.js": ("pending-page.js", "text/javascript"),
}
ROLES = ("creator", "viewer", "both")
UNAVAILABLE_TEMPLATE = "请联系管理员固定含两条预置信息的客户模板，然后重启同事入口。"


class TeamApp(ManualApp):
    def __init__(self, store, transport_factory):
        super().__init__(store, transport_factory)
        self.template = self.template_config()
        self.request_key = secrets.token_bytes(32)

    def template_config(self):
        with self.store.read_snapshot():
            ref = self.store.setting("template") or {}
            policy = self.store.setting("customer_template") or {}
        seeds = policy.get("seeds", [])
        if (not ref.get("docid") or not ref.get("sheet_id") or
                (ref["docid"], ref["sheet_id"]) != (policy.get("docid"), policy.get("sheet_id")) or
                len(seeds) != 2 or any(not s.get("id") or not s.get("description") for s in seeds) or
                seeds[0]["id"] == seeds[1]["id"]):
            return None
        return ref, policy

    def template_ready(self):
        return self.template is not None and self.template == self.template_config()

    def onboard(self, jid, kind, body, tr):
        # ManualApp invokes this hook with the cross-process write lease held.
        if not self.template_ready():
            raise ValueError(UNAVAILABLE_TEMPLATE)
        if self.store.customer_creation(body["title"]) is not None:
            raise ValueError("已有建表任务待核对，请管理员在工作台继续。")
        return super().onboard(jid, kind, body, tr)

    def request_token(self, principal, job_id):
        payload = f"{principal}\0{job_id}".encode("utf-8")
        signature = hmac.new(self.request_key, payload, sha256).hexdigest()
        return f"{job_id:x}.{signature}"

    def request_status(self, principal, token):
        match = re.fullmatch(r"([1-9a-f][0-9a-f]{0,15})\.[0-9a-f]{64}", token)
        if not match:
            return None
        jid = int(match[1], 16)
        if jid >= 2**63 or not hmac.compare_digest(token, self.request_token(principal, jid)):
            return None
        with self.store.db() as db:
            row = db.execute("SELECT status,results FROM jobs WHERE id=? AND target_id=? AND kind='create'",
                             (jid, self.store._active(db))).fetchone()
        if not row:
            return None
        if row["status"] == "done":
            result = json.loads(row["results"])
            if result and result[0].get("url"):
                return {"status": "done", "url": result[0]["url"]}
        elif row["status"] in {"queued", "running"}:
            return {"status": row["status"]}
        return {"status": "failed", "message": "建表未完成，请先联系管理员核对是否已生成客户表，再决定是否重新提交。"}


def preview_login(request):
    hosts = request.headers.get_all("Host", [])
    port = request.server.server_port
    origins = request.headers.get_all("Origin", [])
    if (request.client_address[0] != "127.0.0.1" or len(hosts) != 1 or
            hosts[0] not in {f"127.0.0.1:{port}", f"localhost:{port}"} or
            any(h.lower() == "forwarded" or h.lower().startswith(("x-forwarded-", "tailscale-"))
                for h in request.headers)):
        return None
    same_origin = ["http://" + hosts[0]]
    if origins == same_origin or (request.command == "GET" and not origins):
        return "local-preview"
    return None


def team_handler(app, target, identify):
    class TeamHandler(BaseHTTPRequestHandler):
        def reply(self, status, body, mime="application/json", headers=()):
            payload = body if isinstance(body, bytes) else dump(body).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", mime + "; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Frame-Options", "DENY")
            for name, value in headers:
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(payload)

        def access(self):
            grant = identify(self)
            if grant:
                return grant
            self.reply(403, {"error": "请从已授权的同事入口访问。"})
            return None

        def read_fields(self, expected):
            if self.headers.get_content_type() != "application/json":
                self.reply(415, {"error": "请使用 JSON 提交。"})
                return None
            try:
                lengths = self.headers.get_all("Content-Length", [])
                size = int(lengths[0]) if len(lengths) == 1 else 0
                if not 1 <= size <= 4096 or self.headers.get_all("Transfer-Encoding"):
                    raise ValueError()
                body = json.loads(self.rfile.read(size).decode("utf-8"))
                if not isinstance(body, dict) or body.keys() != expected:
                    raise ValueError()
                return body
            except (ValueError, RecursionError):
                self.reply(400, {"error": "提交的信息格式有误，请刷新页面后重试。"})
                return None

        def do_GET(self):
            access = self.access()
            if not access:
                return
            principal, create, view = access
            path = urlsplit(self.path).path
            if path == "/api/team/session":
                session = {"can_create": create, "can_view": view}
                if create:
                    session["template_ready"] = app.template_ready()
                return self.reply(200, session)
            if path == "/api/team/tables":
                if not view:
                    return self.reply(403, {"error": "此账号没有查看未处理反馈的权限。"})
                clients = [dict(id=c["id"], target_id=target["id"], docid=c["a"]["docid"], last_run=c["last_run"],
                                sheet_id=c["a"]["sheet_id"], enabled=c["enabled"], **view_ref(c["a"]))
                           for c in app.store.clients()]
                return self.reply(200, {"target": target, "clients": clients})
            if path.startswith("/api/team/requests/") and create:
                result = app.request_status(principal, path.removeprefix("/api/team/requests/"))
                if result:
                    return self.reply(200, result)
            if path in ASSETS:
                filename, mime = ASSETS[path]
                return self.reply(200, (ROOT / "ui" / filename).read_bytes(), mime)
            self.reply(404, {"error": "未找到页面或建表请求。"})

        def do_POST(self):
            access = self.access()
            if not access:
                return
            principal, create, view = access
            path = urlsplit(self.path).path
            if path not in ("/api/team/create", "/api/team/pending"):
                return self.reply(404, {"error": "未找到操作。"})
            making = path == "/api/team/create"
            if (making and not create) or (not making and not view):
                return self.reply(403, {"error": "此账号没有执行该操作的权限。"})
            body = self.read_fields({"title"} if making else {"client_id"})
            if body is None:
                return
            try:
                if making:
                    title = body["title"].strip() if isinstance(body["title"], str) else ""
                    if not 1 <= len(title) <= 128 or not title.isprintable():
                        return self.reply(400, {"error": "请输入 1 至 128 字的企业名称。"})
                    if not app.template_ready():
                        return self.reply(409, {"error": UNAVAILABLE_TEMPLATE})
                    job_id = app.start("create", {"title": title, "expected_target_id": target["id"]})
                    return self.reply(202, {"request_id": app.request_token(principal, job_id)})
                cid = body["client_id"]
                if type(cid) is not int or not 1 <= cid < 2**63:
                    return self.reply(400, {"error": "请选择一张已关联的客户表。"})
                if not app.store.client(cid):
                    return self.reply(404, {"error": "此客户表未关联到当前入口。"})
                return self.reply(200, app.pending_table({"client_id": cid, "expected_target_id": target["id"]}))
            except BusyError:
                return self.reply(409, {"error": "工作台正在执行其他操作，请稍后重试。"})
            except (ValueError, RuntimeError, OSError, sqlite3.Error):
                return self.reply(502, {"error": "操作未完成，请联系管理员核对企微登录和表格授权。"})

    return TeamHandler


def team_workspace(db_path, target_id, transport_factory):
    if not Path(db_path).is_file():
        raise ValueError("请先在本机管理工作台关联 B 总表。")
    if target_id is None:
        current = ManualStore(db_path).setting("target")
        target_id = current["docid"] if current else ""
    store = ManualStore(db_path, target_id=target_id)
    ref = store.setting("target")
    if not ref:
        raise ValueError("找不到已关联的 B 总表，请在本机管理工作台先关联。")
    target = {"id": ref["docid"], "title": ref["name"]}
    return TeamApp(store, transport_factory or ManualTransport), target


def make_server(db_path, port, *, origin=None, creators=(), viewers=(), preview_role=None,
                target_id=None, transport_factory=None):
    creators, viewers = login_set(creators), login_set(viewers)
    if preview_role is not None:
        if preview_role not in ROLES or origin is not None or creators or viewers:
            raise ValueError("本机预览角色不能与共享地址或同事名单同时使用。")
    elif not origin or not (creators or viewers):
        raise ValueError("共享入口需要 HTTPS 地址和至少一位有明确权限的同事。")
    else:
        origin = https_origin(origin)
    if not 0 <= port <= 65535:
        raise ValueError("本机端口应在 0 至 65535 之间。")

    def identify(request):
        if preview_role:
            principal = preview_login(request)
            create = preview_role in ("creator", "both")
            view = preview_role in ("viewer", "both")
        else:
            principal = proxy_login(request, origin)
            create = principal in creators
            view = principal in viewers
        return (principal, create, view) if principal and (create or view) else None

    app, target = team_workspace(db_path, target_id, transport_factory)
    server = ThreadingHTTPServer(("127.0.0.1", port), team_handler(app, target, identify))
    server.target = target
    return server


def main(argv=None):
    parser = argparse.ArgumentParser(description="同事入口：按固定模板建客户表和查看未处理反馈")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB, help="本机工作台的 SQLite 文件")
    parser.add_argument("--port", type=int, default=8891, help="本机端口，默认 8891")
    parser.add_argument("--target", help="固定使用的已关联 B 文档 ID，默认使用启动时选中的 B")
    parser.add_argument("--origin", help="Tailscale Serve 的完整 HTTPS 根地址")
    parser.add_argument("--creator", action="append", default=[], help="可建表的 Tailscale 登录邮箱，可重复")
    parser.add_argument("--viewer", action="append", default=[], help="可看未处理反馈的 Tailscale 登录邮箱，可重复")
    parser.add_argument("--preview-role", choices=ROLES, help="仅供本机直接访问的预览角色")
    args = parser.parse_args(argv)
    try:
        with make_server(args.db, args.port, origin=args.origin, creators=args.creator, viewers=args.viewer,
                         preview_role=args.preview_role, target_id=args.target) as server:
            public_url = args.origin or f"http://127.0.0.1:{server.server_port}"
            print(f"同事入口 {public_url} · 关联总表「{server.target['title']}」", flush=True)
            server.serve_forever()
    except KeyboardInterrupt:
        return 0
    except (ValueError, OSError, sqlite3.Error) as exc:
        parser.exit(1, f"{exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
