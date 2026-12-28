import json
import os
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from research_loop import gate, sandbox
from research_loop.explore import explore, load_plan, overview, run_once
from research_loop.gate import Answers, Gate
from research_loop.journal import Journal
from research_loop.study import StudyError

TASK = """
import json, sys
from pathlib import Path
if sys.argv[1] == "prepare":
    Path(sys.argv[2], "x.txt").write_text(sys.argv[4])
else:
    print(json.dumps({"score": 1, "items": {"0": 1}, "notes": Path(sys.argv[3], "said.json").read_text()}))
"""
AGENT = """
import json, os, socket, sys
from urllib.request import Request, urlopen
def ask(text):
    body = json.dumps({"model": os.environ["OPENAI_MODEL"], "messages": [{"role": "user", "content": text}]}).encode()
    head = {"Authorization": "Bearer " + os.environ["OPENAI_API_KEY"]}
    with urlopen(Request(os.environ["OPENAI_BASE_URL"] + "/chat/completions", body, head), timeout=20) as reply:
        return json.load(reply)["choices"][0]["message"]["content"]
said = [ask(text) for text in QUESTIONS]
try:
    socket.create_connection(("127.0.0.1", PORT), timeout=2)
    outside = "连上了"
except OSError:
    outside = "连不上"
open(sys.argv[2] + "/said.json", "w").write(json.dumps([said, outside, "real-key" in str(os.environ)]))
"""


class Upstream(BaseHTTPRequestHandler):
    """假的模型服务：第几次被问到，就回答几。"""
    def do_POST(self):
        server = self.server
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        with server.lock:
            server.asked.append((self.headers["Authorization"], body))
            count = len(server.asked)
        reply = {"choices": [{"message": {"content": str(count)}}],
                 "usage": {"prompt_tokens": 10, "completion_tokens": 2, "prompt_cache_hit_tokens": 4}}
        self.send_response(server.status)
        self.end_headers()
        self.wfile.write(json.dumps(reply if server.status == 200 else {"error": "余额不足"}).encode())

    def log_message(self, *_):
        pass


class GateTest(unittest.TestCase):
    def setUp(self):
        self.upstream = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
        self.upstream.lock, self.upstream.asked, self.upstream.status = threading.Lock(), [], 200
        threading.Thread(target=self.upstream.serve_forever, args=(0.05,), daemon=True).start()
        self.addCleanup(self.upstream.server_close)
        self.addCleanup(self.upstream.shutdown)
        environment = patch.dict(os.environ, {"FAKE_KEY": "real-key", "RESEARCH_MODEL_ENV": "", "NO_PROXY": "127.0.0.1"})
        environment.start()
        self.addCleanup(environment.stop)
        self.model = {"name": "small", "calls": 5, "key": "FAKE_KEY", "url": f"http://127.0.0.1:{self.upstream.server_port}",
                      "options": {"max_tokens": 9}}

    def plan(self, *questions, more={}):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        (root / "task.py").write_text(TASK, encoding="utf-8")
        (root / "agent.py").write_text(f"QUESTIONS, PORT = {list(questions)!r}, {self.upstream.server_port}" + AGENT, encoding="utf-8")
        (root / "plan.json").write_text(json.dumps({
            "goal": "g", "metric": "score", "editable": ["agent.py"], "model": self.model, "timeout": 30,
            "prepare": ["{python}", "task.py", "prepare", "{input}", "{answer}", "{seed}", "{split}"],
            "run": ["{python}", "agent.py", "{input}", "{output}", "{seed}"],
            "score": ["{python}", "task.py", "score", "{answer}", "{output}"]} | more), encoding="utf-8")
        return load_plan(root / "plan.json")

    @unittest.skipUnless(sandbox.available(), "这台电脑没有可用的隔离环境")
    def test_isolated_code_can_ask_the_model_and_nothing_else(self):
        plan, files = self.plan("你好")
        row = run_once(plan, files, "dev", 0)
        self.assertEqual(row["status"], "ok", row.get("error"))
        self.assertEqual(json.loads(row["notes"]), [["1"], "连不上", False])
        self.assertEqual(row["model"], {"calls": 1, "reused": 0, "input": 10, "cached": 4, "output": 2, "paid": 0})
        key, body = self.upstream.asked[0]
        self.assertEqual((key, body["model"], body["max_tokens"]), ("Bearer real-key", "small", 9))

    def test_same_question_is_paid_once_across_versions(self):
        answers = Answers()
        first, second = self.plan("甲", "甲", "乙"), self.plan("甲", "甲", "丙")
        said = [json.loads(run_once(*p, "dev", 0, False, answers)["notes"])[0] for p in (first, second)]
        # 一次运行里问两遍同一句，是两个回答；换一版代码再问，拿到的还是那两个。
        self.assertEqual(said, [["1", "2", "3"], ["1", "2", "4"]])
        run_once(*second, "dev", 1, False, answers)  # 换一批题就重新问
        self.assertEqual(len(self.upstream.asked), 7)

    def test_too_many_calls_count_against_the_code(self):
        self.model["calls"] = 2
        row = run_once(*self.plan("甲", "乙", "丙"), "dev", 0, False, Answers())
        self.assertEqual(row["status"], "failed")
        self.assertIn("429", row["error"])

    def test_outage_is_not_blamed_on_the_code(self):
        self.upstream.status = 402
        with self.assertRaisesRegex(OSError, "模型服务不接受请求：HTTP 402"):
            run_once(*self.plan("甲"), "dev", 0, False, Answers())
        self.upstream.status = 503
        with patch.object(gate, "WAITS", (0, 0)), self.assertRaisesRegex(OSError, "一直没有正常回答"):
            run_once(*self.plan("甲"), "dev", 0, False, Answers())
        self.assertEqual(len(self.upstream.asked), 1 + 3)

    def test_spending_stops_at_the_budget_and_can_go_on(self):
        self.model |= {"prices": {"input": 100_000, "cached": 0, "output": 200_000}}  # 每次提问 0.6 + 0.4 = 1
        with self.assertRaisesRegex(StudyError, "budget"):
            self.plan("甲", more={"model": self.model | {"budget": -1}})
        plan, files = self.plan("甲", "乙", more={"model": self.model | {"budget": 3}, "workers": 1, "by_item": True, "test_seeds": 3})
        changed = {"agent.py": files["agent.py"].replace("'甲', ", "")}  # 少问一句，剩下那句和原来的一样，不另花钱
        commits = [{"id": "abc1234", "title": "少问一句", "files": changed}]
        with TemporaryDirectory() as directory:
            journal = Journal(Path(directory) / "db.sqlite3")
            with self.assertRaisesRegex(OSError, "已经花了 4，到了上限 3"):
                explore(journal, plan, files, isolated=False, commits=commits)
            study = journal.list_campaigns()[0]["id"]
            self.assertEqual((overview(journal, study)["paid"], len(self.upstream.asked)), (4, 4))
            explore(journal, study_id=study, budget=9)
            view = overview(journal, study)
        self.assertEqual((view["paid"], len(self.upstream.asked), view["runs"]), (6, 6, 6))
        self.assertEqual([view["cost"]["price"], view["ideas"][0]["cost"]["price"]], [2000, 1000])

    def test_window_rules(self):
        def post(window, body, token=None, path="/chat/completions"):
            env = window.env()
            request = Request(env["OPENAI_BASE_URL"] + path, json.dumps(body).encode(),
                              {"Authorization": "Bearer " + (token or env["OPENAI_API_KEY"])})
            try:
                return urlopen(request, timeout=10).status
            except HTTPError as error:
                error.close()
                return error.code
        hello = {"messages": [{"role": "user", "content": "你好"}]}
        with Gate(self.model, "real-key", Answers(), "x") as window:
            self.assertEqual(post(window, hello), 200)
            self.assertEqual(post(window, hello, token="猜的".encode().hex()), 401)
            self.assertEqual(post(window, hello | {"model": "big"}), 403)
            self.assertEqual(post(window, hello, path="/files"), 404)
            self.assertEqual(post(window, hello | {"stream": True}), 400)
            self.assertEqual(post(window, ["不是对象"]), 400)
        self.assertEqual(len(self.upstream.asked), 1)

    def test_many_questions_at_once(self):
        with Gate(self.model | {"calls": 200}, "real-key", Answers(), "x") as window:
            env, results = window.env(), []

            def ask(i):
                body = json.dumps({"messages": [{"role": "user", "content": str(i % 50)}]}).encode()
                request = Request(env["OPENAI_BASE_URL"] + "/chat/completions", body, {"Authorization": "Bearer " + env["OPENAI_API_KEY"]})
                with urlopen(request, timeout=20) as reply:
                    results.append(reply.status)
            threads = [threading.Thread(target=ask, args=(i,)) for i in range(150)]
            [t.start() for t in threads]
            [t.join() for t in threads]
        self.assertEqual(results, [200] * 150)


if __name__ == "__main__":
    unittest.main()
