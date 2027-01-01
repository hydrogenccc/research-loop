"""几个测试共用的：临时仓库，在里面跑一次检查，还有假的模型服务。"""

import json
import os
import subprocess
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from research_loop.audit import audit
from research_loop.plan import load
from research_loop.runner import prepare, run_once
from research_loop.store import Store

# 每批 100 道题。答对的把握就是代码里写的 LEVEL，同一道题的运气对每一版都一样。
TASK = """
import json, sys
from pathlib import Path
if sys.argv[1] == "prepare":
    Path(sys.argv[2], "x.json").write_text(json.dumps([int(sys.argv[4]) * 100 + i for i in range(100)]))
else:
    print(json.dumps({"items": json.loads(Path(sys.argv[3], "y.json").read_text())}))
"""
AGENT = """import json, random, sys
LEVEL = {level}  # {note}
questions = json.load(open(sys.argv[1] + "/x.json"))
got = {{q: int(random.Random(q).random() < LEVEL) for q in questions}}
json.dump(got, open(sys.argv[2] + "/y.json", "w"))
"""
PLAN = {"goal": "答得更准", "editable": ["agent.py"], "batches": 5, "timeout": 20, "prepare": ["{python}", "task.py", "prepare", "{input}", "{answer}", "{batch}"],
        "run": ["{python}", "agent.py", "{input}", "{output}"], "score": ["{python}", "task.py", "score", "{answer}", "{output}"]}


class Repo(unittest.TestCase):
    """一个临时仓库。分支 start 是改动之前，main 是改动之后。"""

    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve() / "仓库"
        self.root.mkdir()
        self.git("init", "-q", "-b", "main")
        self.store, self.said = Store(), []
        self.addCleanup(self.store.close)

    def git(self, *args):
        return subprocess.run(["git", "-C", self.root, "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                              check=True, capture_output=True, text=True).stdout

    def write(self, files):
        for name, text in files.items():
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            (self.root / name).write_text(text if isinstance(text, str) else json.dumps(text, ensure_ascii=False), encoding="utf-8")

    def save(self, title, files=None, level=None):
        """提交一次。写 level 就是换一个答对的把握。"""
        self.write({"agent.py": AGENT.format(level=level, note=title)} if level is not None else files)
        self.git("add", ".")
        self.git("commit", "-qm", title)

    def start(self):
        """把现在这一版当成改动之前的。"""
        self.git("branch", "-f", "start")

    def begin(self, **plan):
        """放好出题和打分的程序、计划，和答对四成的起点。"""
        self.save("起点", {"task.py": TASK, "plan.json": PLAN | plan, "agent.py": AGENT.format(level=.4, note="起点")})
        self.start()

    def audit(self, span="start..main", isolated=False, store=None, **more):
        self.said = []
        return audit(*load(self.root / "plan.json", span), store or self.store, isolated, self.said.append, **more)

    def verdicts(self, report):
        return [version.found.verdict for version in report.versions[1:]]

    def once(self, batch=0, isolated=False, store=None, purse=None, files=None):
        """main 上的代码答一批题，返回那条记录。"""
        plan, history = load(self.root / "plan.json", "start..main")
        read = history.reader(history.end)
        files = files or {name: read(name) for name in (*history.end, *plan.entry) if name.endswith((".py", ".txt")) and read(name) and name not in plan.sealed}
        with TemporaryDirectory() as place:
            return run_once(plan, files, prepare(plan, batch, Path(place).resolve()), isolated, store or self.store, purse)


class Upstream(BaseHTTPRequestHandler):
    """假的模型服务和外部接口。第几次被问到，就回答几。"""

    protocol_version = "HTTP/1.1"

    def answer(self):
        server, path = self.server, self.path.partition("?")[0]
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        body = json.loads(raw) if raw[:1] == b"{" else raw.decode()
        with server.lock:
            server.asked.append({"path": self.path, "key": self.headers.get("Authorization") or self.headers.get("x-api-key"), "body": body, "method": self.command})
            count = sum(one["path"].partition("?")[0] == path for one in server.asked)
        time.sleep(server.slow)
        blank, status = isinstance(body, dict) and body.get("max_tokens") == 1, server.status  # 先思考的模型，还没开口就到了长度上限
        calls, look = isinstance(body, dict) and body.get("tools"), json.dumps({"room": "客厅"}, ensure_ascii=False)  # 给了函数就要求调用它
        if path.endswith("/chat/completions"):
            said = {"content": "", "reasoning_content": "想"} if blank else {"content": str(count)}
            if calls:
                said = {"content": None, "tool_calls": [{"id": "c", "type": "function", "function": {"name": "look", "arguments": look}}]}
            reply = {"choices": [{"index": 0, "message": {"role": "assistant"} | said, "finish_reason": "length" if blank else "tool_calls" if calls else "stop"}],
                     "usage": {"prompt_tokens": 10, "completion_tokens": 2, "prompt_cache_hit_tokens": 4}}
        elif path.endswith("/messages"):
            said = {"type": "tool_use", "id": "c", "name": "look", "input": json.loads(look)} if calls else {"type": "text", "text": str(count)}
            reply = {"id": "msg", "type": "message", "role": "assistant", "content": [said], "stop_reason": "tool_use" if calls else "end_turn",
                     "usage": {"input_tokens": 6, "cache_read_input_tokens": 4, "output_tokens": 2}}
        elif path.endswith("/responses"):
            said = ({"type": "function_call", "id": "f", "call_id": "c", "name": "look", "arguments": look, "status": "completed"} if calls else
                    {"type": "message", "id": "m", "role": "assistant", "status": "completed", "content": [{"type": "output_text", "text": str(count), "annotations": []}]})
            reply = {"id": "resp", "object": "response", "status": "completed", "output": [said],
                     "usage": {"input_tokens": 10, "input_tokens_details": {"cached_tokens": 4}, "output_tokens": 2, "total_tokens": 12}}
        elif path.endswith("/embeddings"):  # 一次最多收 3 段；向量的第一个数是文字的长度。故意倒着返回
            texts = body["input"]
            reply = {"data": [{"index": i, "embedding": [len(t), 0.5]} for i, t in enumerate(texts)][::-1], "usage": {"prompt_tokens": 100 * len(texts)}}
            status = 400 if len(texts) > 3 or any("太长" in t for t in texts) else status
        elif path.endswith(("/rerank", "/reranks")):  # 分数是文字的长度，从高到低返回。/reranks 那家不说用了多少 token
            ranked = sorted(enumerate(body["documents"]), key=lambda one: -len(one[1]))
            reply = {"path": self.path, "results": [{"index": i, "relevance_score": len(text)} for i, text in ranked]} | ({"usage": {"total_tokens": 50}} if path.endswith("rerank") else {})
        else:  # 外部工具：每次的结果都不一样，像搜索引擎那样
            reply = {"第几次": count, "地址": self.path, "内容": body}
        data = json.dumps(reply if status == 200 else {"error": "余额不足"}, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = do_DELETE = answer

    def log_message(self, *_):
        pass


class Served(Repo):
    """旁边开着一个假的模型服务。"""

    def setUp(self):
        super().setUp()
        self.upstream = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
        self.upstream.lock, self.upstream.asked, self.upstream.status, self.upstream.slow, self.upstream.daemon_threads = threading.Lock(), [], 200, 0, True
        threading.Thread(target=self.upstream.serve_forever, args=(0.05,), daemon=True).start()
        self.addCleanup(self.upstream.server_close)
        self.addCleanup(self.upstream.shutdown)
        environment = patch.dict(os.environ, {"FAKE_KEY": "real-key", "VECTOR_KEY": "real-key-2", "RESEARCH_MODEL_ENV": "", "NO_PROXY": "127.0.0.1"})
        environment.start()
        self.addCleanup(environment.stop)
        self.url = f"http://127.0.0.1:{self.upstream.server_port}"
        self.model = {"name": "small", "calls": 5, "key": "FAKE_KEY", "url": self.url, "options": {"max_tokens": 9}}
        self.vectors = {"name": "bge", "key": "VECTOR_KEY", "url": self.url + "/v1", "price": 10_000}  # 每段 100 个 token，正好 1 元
        self.prices = {"input": 100_000, "cached": 0, "output": 200_000}  # 每次提问 0.6 + 0.4 = 1 元

    def asked(self, path):
        """真的问到服务那里的，按接口挑出来。"""
        return [one["body"] for one in self.upstream.asked if one["path"].partition("?")[0].endswith(path)]
