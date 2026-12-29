"""本地工作台：查看研究、确认结论、检查已有结果。只监听本机，页面不能启动实验命令。"""

from __future__ import annotations

import argparse
import hmac
import json
import secrets
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory

from research_loop.check import (
    ALIASES,
    CheckError,
    _flatten,
    _number,
    _pick,
    _rows,
    check,
)
from research_loop.check_report import as_html
from research_loop.journal import DEFAULT, Journal
from research_loop.study import StudyError
from research_loop.view import any_decide, any_overview, command, list_studies

MAX_BODY = 20_000_000


class BadRequest(ValueError):
    """请求缺少内容或格式不对。"""


def _text(body, name, required=True):
    value = body.get(name)
    if value in (None, "") and not required:
        return None
    if not isinstance(value, str) or not value.strip():
        raise BadRequest({"who": "请写上你的名字", "reason": "请写一句理由"}.get(name, f"缺少 {name}"))
    return value.strip()


def _saved(directory, body):
    """把上传的记录放进临时文件夹。文件名只用来判断格式和显示。"""
    name = Path(_text(body, "name")).name
    if Path(name).suffix not in (".csv", ".json", ".jsonl"):
        raise BadRequest("只支持 .csv、.json 和 .jsonl")
    path = Path(directory) / name
    path.write_text(_text(body, "text"), encoding="utf-8")
    return path


def columns(body):
    """读出文件里有哪些方法和指标，供页面选择。"""
    with TemporaryDirectory() as directory:
        path = _saved(directory, body)
        try:
            rows = [_flatten(r) for _, r in _rows(path) if isinstance(r, dict)]
        except ValueError as error:
            raise BadRequest(f"{path.name} 读不出来：{error}") from error
    chosen = _text(body, "method_col", required=False)
    picked = [_pick(r, "method", {"method": chosen} if chosen else {}) for r in rows]
    names = list(dict.fromkeys(str(k) for r in rows for k in r if k is not None))
    numeric = [n for n in names if any(_number(r.get(n)) is not None for r in rows)
               and n.lower() not in ALIASES["seed"]]
    return {"rows": len(rows), "columns": names, "metrics": numeric,
            "methods": sorted({m for m in picked if m})}


def check_claim(body):
    def pairs(name):
        value = body.get(name) or {}
        if not isinstance(value, dict):
            raise BadRequest(f"{name} 格式不对")
        return {str(k): str(v).strip() for k, v in value.items() if str(v).strip()}
    method_col = _text(body, "method_col", required=False)
    with TemporaryDirectory() as directory:
        report = check(_saved(directory, body), f"{_text(body, 'better')} > {_text(body, 'worse')}",
                       _text(body, "metric"), bool(body.get("lower_is_better")),
                       reported=pairs("reported"), where=pairs("where"),
                       columns={"method": method_col} if method_col else None,
                       looks=body.get("looks", 1))
    created = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M %Z")
    return {"verdict": report.verdict, "clean": report.clean, "html": as_html(report, created)}


def studies(journal):
    out = []
    for item, view in list_studies(journal):
        end = view["conclusion"] or {}
        verdict = end.get("verdict")
        if end and view.get("kind") == "explore":
            verdict = "有改进" if end.get("held") else "不能确认" if "held" in end else "没有找到改进"
        out.append({"id": item["id"], "title": item["title"], "at": item["created_at"], "status": view["status"], "verdict": verdict})
    return out


def decide_study(journal, study_id, body):
    if not isinstance(body.get("accept"), bool):
        raise BadRequest("缺少决定")
    any_decide(journal, study_id, _text(body, "who"), body["accept"], _text(body, "reason"))
    return any_overview(journal, study_id)


def handler(journal, port, token):
    here = json.dumps({"file": str(journal.path.absolute()), "command": command(journal)}, ensure_ascii=False)
    page = Path(__file__).with_name("desk.html").read_text(encoding="utf-8").replace("__TOKEN__", token).replace(
        "__HERE__", here.replace("<", "\\u003c"))
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}

    class Handler(BaseHTTPRequestHandler):
        def send(self, status, payload, kind="application/json"):
            body = (payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)).encode()
            self.send_response(status)
            self.send_header("Content-Type", f"{kind}; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Frame-Options", "DENY")
            self.end_headers()
            self.wfile.write(body)

        def allowed(self):
            # 防止别的网页借用户的浏览器访问本机服务。
            return self.headers.get("Host") in hosts and hmac.compare_digest(
                self.headers.get("X-Desk-Token", ""), token)

        def do_GET(self):
            if self.path == "/" and self.headers.get("Host") in hosts:
                self.send(200, page, "text/html")
            else:
                self.answer(self.get)

        def do_POST(self):
            self.answer(self.post)

        def get(self, parts):
            match parts:
                case ["api", "studies"]:
                    return studies(journal)
                case ["api", "studies", study_id]:
                    return any_overview(journal, study_id)
            raise BadRequest("没有这个地址")

        def post(self, parts):
            body = self.body()
            match parts:
                case ["api", "columns"]:
                    return columns(body)
                case ["api", "check"]:
                    return check_claim(body)
                case ["api", "studies", study_id, "decide"]:
                    return decide_study(journal, study_id, body)
            raise BadRequest("没有这个地址")

        def body(self):
            size = self.headers.get("Content-Length", "")
            if not size.isdigit() or not 0 < int(size) <= MAX_BODY:
                raise BadRequest("文件是空的，或超过了 20 MB")
            body = json.loads(self.rfile.read(int(size)))
            if not isinstance(body, dict):
                raise BadRequest("请求必须是对象")
            return body

        def answer(self, work):
            if not self.allowed():
                self.send(403, {"error": "请从工作台页面操作，或刷新页面后重试"})
                return
            try:
                self.send(200, work(self.path.strip("/").split("/")))
            except (BadRequest, CheckError, StudyError, json.JSONDecodeError) as error:
                self.send(400, {"error": str(error)})
            except Exception as error:  # 页面上要看得到失败
                self.log_error("%s: %s", type(error).__name__, error)
                self.send(500, {"error": f"出错了：{type(error).__name__}: {error}"})

        def log_request(self, *args):
            pass

    return Handler


def main():
    parser = argparse.ArgumentParser(prog="research-loop-desk", description=__doc__)
    parser.add_argument("--port", type=int, default=4180)
    parser.add_argument("--db", type=Path, default=DEFAULT)
    parser.add_argument("--no-browser", action="store_true", help="不自动打开浏览器")
    args = parser.parse_args()
    server = ThreadingHTTPServer(("127.0.0.1", args.port),
                                 handler(Journal(args.db), args.port, secrets.token_urlsafe(24)))
    url = f"http://127.0.0.1:{args.port}"
    print(f"工作台：{url}（按 Ctrl+C 停止）", flush=True)
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
