"""Local, manual WeCom CLI workspace. Run python -m wecom_sheet_sync.manual --help."""
from __future__ import annotations

import argparse
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit
from urllib.request import urlopen
import webbrowser

from .manual_app import ManualApp
from .manual_store import BusyError, ManualStore, dump

ROOT = Path(__file__).resolve().parent
USER_DATA = Path(os.environ["LOCALAPPDATA"]) if os.environ.get("LOCALAPPDATA") else Path.home() / ".local" / "share"
DEFAULT_DB = USER_DATA / "wecom-sheet-sync" / "workspace.sqlite3"
ASSETS = {"/": ("manual.html","text/html"), "/manual.js": ("manual.js","text/javascript"),
          "/manual.css": ("manual.css","text/css"), "/workbench-pages.js": ("workbench-pages.js","text/javascript"),
          "/workbench-pages.css": ("workbench-pages.css","text/css"),
          "/pending-page.css": ("pending-page.css","text/css"), "/pending-page.js": ("pending-page.js","text/javascript")}


def handler(app):
    class Handler(BaseHTTPRequestHandler):
        access_denied = "仅限本机访问。"

        def health(self):
            return {"app":"wecom-manual","db":str(app.store.path)}

        def reply(self, status, body, mime="application/json"):
            payload = body if isinstance(body,bytes) else dump(body).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", mime + "; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy","no-referrer")
            self.send_header("X-Frame-Options","DENY")
            self.end_headers()
            self.wfile.write(payload)

        def local(self):
            port = self.server.server_port
            hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
            origin = self.headers.get("Origin")
            return self.headers.get("Host") in hosts and (not origin or origin in {"http://" + h for h in hosts})

        def do_GET(self):
            if not self.local():
                return self.reply(403, {"error":self.access_denied})
            path = urlsplit(self.path).path
            if path == "/api/state":
                return self.reply(200, app.state())
            if path == "/api/health":
                return self.reply(200, self.health())
            if path not in ASSETS:
                return self.reply(404, {"error":"未找到页面。"})
            filename, mime = ASSETS[path]
            return self.reply(200,(ROOT / "ui" / filename).read_bytes(), mime)

        def do_POST(self):
            if not self.local():
                return self.reply(403, {"error":self.access_denied})
            if self.headers.get_content_type() != "application/json":
                return self.reply(415, {"error":"请使用 JSON 提交。"})
            try:
                size = int(self.headers.get("Content-Length","0"))
                if size < 1 or size > 65536:
                    raise ValueError("提交的数据长度无效。")
                body = json.loads(self.rfile.read(size))
                if not isinstance(body,dict):
                    raise ValueError("表单格式无效。")
                path = urlsplit(self.path).path
                if path == "/api/discovery/search":
                    return self.reply(200,app.search(body))
                if path == "/api/pending/table":
                    return self.reply(200,app.pending_table(body))
                if match := re.fullmatch(r"/api/reviews/(\d+)/ignore",path):
                    return self.reply(200,app.set_review_ignored(int(match[1]),body,ignored=True))
                if match := re.fullmatch(r"/api/ignored-reviews/(\d+)/restore",path):
                    return self.reply(200,app.set_review_ignored(int(match[1]),body,ignored=False))
                if path == "/api/jobs/clear":
                    with app.store.read_snapshot():
                        app.expect_target(body,required=True)
                        current = app.store.setting("target")
                    count = app.store.clear_jobs(expected_target_id=current["docid"] if current else "")
                    return self.reply(200, {"ok":True,"count":count})
                if path in ("/api/targets/select","/api/clients/move","/api/discovery/preference",
                            "/api/discovery/preferences","/api/reviews/clear"):
                    with closing(app.store.acquire()):
                        app.expect_target(body,required=True)
                        response = {"ok":True}
                        if path == "/api/targets/select":
                            app.store.select_target(body.get("docid"))
                        elif path == "/api/clients/move":
                            current = app.store.setting("target")
                            if not current:
                                raise ValueError("请先关联 B 总表。")
                            app.store.move_clients(body.get("client_ids"),body.get("destination"),current["docid"])
                        elif path == "/api/discovery/preferences":
                            app.store.set_ignored_many(body.get("selections"),body.get("ignored"))
                        elif path == "/api/discovery/preference":
                            app.store.set_ignored(body.get("docid"),body.get("ignored"),body.get("expected_status"))
                        else:
                            response["count"] = app.store.clear_reviews()
                    return self.reply(200,response)
                if path == "/api/targets":
                    kind = "add_target"
                elif path == "/api/clients/batch":
                    kind = "register_batch"
                elif path == "/api/jobs":
                    kind = body.get("kind")
                    if kind not in ("sync","preview"):
                        raise ValueError("请选择同步或预览。")
                elif path in ("/api/clients","/api/template"):
                    kind = "register" if path == "/api/clients" else "create"
                elif m := re.fullmatch(r"/api/clients/(\d+)",path):
                    with closing(app.store.acquire()):
                        app.expect_target(body,required=True)
                        app.store.set_enabled(int(m[1]),body.get("enabled"))
                    return self.reply(200, {"ok":True})
                elif m := re.fullmatch(r"/api/reviews/(\d+)",path):
                    kind = "resolve"
                    body["id"] = int(m[1])
                else:
                    return self.reply(404, {"error":"未找到操作。"})
                return self.reply(202, {"job_id":app.start(kind,body,require_scope=True)})
            except BusyError as exc:
                return self.reply(409, {"error":str(exc)})
            except (TypeError, ValueError) as exc:
                return self.reply(400, {"error":str(exc)})

        def log_message(self, fmt, *args):
            pass
    return Handler


def serve(app, port, open_browser):
    url = f"http://127.0.0.1:{port}/"
    try:
        server = ThreadingHTTPServer(("127.0.0.1",port),handler(app))
    except OSError:
        try:
            with urlopen(url+"api/health",timeout=2) as resp:
                health = json.load(resp)
            if health == {"app":"wecom-manual","db":str(app.store.path)}:
                if open_browser:
                    webbrowser.open(url)
                print("工作台已运行",url)
                return
        except (OSError, ValueError):
            pass
        raise ValueError(f"端口 {port} 正在被其他程序使用。") from None
    try:
        with closing(app.store.acquire()):
            app.store.recover_jobs()
    except BusyError:
        pass
    print("手动同步工作台",url,flush=True)
    if open_browser:
        webbrowser.open(url)
    with server:
        server.serve_forever()


def main(argv=None):
    parser = argparse.ArgumentParser(description="企微智能表手动同步工作台")
    parser.add_argument("--db",type=Path,default=DEFAULT_DB,help="工作台 SQLite 文件")
    cmds = parser.add_subparsers(dest="command",required=True)
    web = cmds.add_parser("serve",help="启动本地页面")
    web.add_argument("--port",type=int,default=8883)
    web.add_argument("--open",action="store_true")
    setup = cmds.add_parser("setup",help="首次配置 A 模板和 B 总表")
    setup.add_argument("--source-url",required=True)
    setup.add_argument("--target-url",required=True)
    setup.add_argument("--ledger",type=Path,help="可选，导入已验证的配对记录")
    template = cmds.add_parser("customer-template",help="固定客户模板及两条排除同步的预置行")
    template.add_argument("--url",required=True,help="模板数据子表的企微链接")
    cmds.add_parser("list",help="查看已接入的表")
    for cmd in ("preview","sync"):
        action = cmds.add_parser(cmd,help="预览变更" if cmd=="preview" else "执行同步")
        action.add_argument("--client",type=int,action="append",help="仅选择指定的 A 表 ID，可重复")
    args = parser.parse_args(argv)
    try:
        app = ManualApp(ManualStore(args.db))
        if args.command == "serve":
            serve(app,args.port,args.open)
        elif args.command == "setup":
            print(app.configure(args.source_url,args.target_url,args.ledger))
        elif args.command == "customer-template":
            print(app.pin_customer_template(args.url))
        elif args.command == "list":
            for c in app.store.clients():
                print(c["id"],c["name"],c["a"]["sheet_title"],"启用" if c["enabled"] else "暂停",f'{c["mapped_count"]} 对记录')
        else:
            jid = app.start(args.command,{"client_ids":args.client},background=False)
            job = next(j for j in app.store.jobs() if j["id"] == jid)
            print(job["message"])
            for result in job["results"]:
                counts = result["counts"]
                print(f'{result["client_title"]}  新增 {counts["added"]}  更新A {counts["updated_a"]}  '
                      f'更新B {counts["updated_b"]}  补默认值 {counts.get("filled_defaults",0)}  '
                      f'跳过预置行 {counts.get("excluded",0)}  已忽略 {counts.get("ignored",0)}  '
                      f'相同 {counts["unchanged"]}  人工 {counts["review"]}')
                for d in result["details"]:
                    if d["kind"] == "review":
                        print(" ",d.get("source_id") or "", d["message"])
            if job["status"] != "done" or any(r["counts"]["review"] for r in job["results"]):
                return 1
    except (ValueError,OSError,RuntimeError) as exc:
        print(str(exc),file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
