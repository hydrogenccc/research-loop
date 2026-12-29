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
from research_loop.explore import explore
from research_loop.gate import Answers, Gate
from research_loop.journal import Journal
from research_loop.lab import COSTLY, KEPT
from research_loop.plan import load_plan
from research_loop.runner import run_once
from research_loop.study import StudyError
from research_loop.trouble import explain
from research_loop.view import overview

TASK = """
import json, sys
from pathlib import Path
if sys.argv[1] == "prepare":
    Path(sys.argv[2], "x.txt").write_text(sys.argv[4])
else:
    print(json.dumps({"score": 1, "items": {"0": 1}, "notes": Path(sys.argv[3], "said.json").read_text()}))
"""
MORE_IS_BETTER = TASK.replace('print(json.dumps({"score": 1, "items": {"0": 1},', '''n = len(json.loads(Path(sys.argv[3], "said.json").read_text())[0])
    print(json.dumps({"score": n / 9, "items": {"0": n / 9},''')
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

    def agent(self, *questions):
        return f"QUESTIONS, PORT = {list(questions)!r}, {self.upstream.server_port}" + AGENT

    def plan(self, *questions, more={}, task=TASK):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        (root / "task.py").write_text(task, encoding="utf-8")
        (root / "agent.py").write_text(self.agent(*questions), encoding="utf-8")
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
            with self.assertRaisesRegex(OSError, "已经花了 3，到了上限 3"):  # 停在一次运行的中间
                explore(journal, plan, files, isolated=False, commits=commits)
            study = journal.list_campaigns()[0]["id"]
            self.assertEqual((overview(journal, study)["paid"], len(self.upstream.asked)), (3, 3))
            explore(journal, study_id=study, budget=9)
            view = overview(journal, study)
        self.assertEqual((view["paid"], len(self.upstream.asked), view["runs"]), (6, 6, 6))
        self.assertEqual([view["cost"]["price"], view["ideas"][0]["cost"]["price"]], [2000, 1000])

    def test_runs_going_at_the_same_time_share_one_budget(self):
        self.model |= {"prices": {"input": 100_000, "cached": 0, "output": 200_000}, "calls": 50}
        answers, results = Answers(study="甲", most=10), []

        def run(name):
            with Gate(self.model, "real-key", answers, name) as window:
                for i in range(20):  # 一个接一个地问，所以每个窗口最多有一次还没回来
                    results.append(window.answer({"messages": [{"role": "user", "content": str(i)}]})[0])
        threads = [threading.Thread(target=run, args=(str(n),)) for n in range(4)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertTrue(10 <= answers.spent <= 13, answers.spent)
        self.assertEqual((results.count(200), len(self.upstream.asked), len(results)), (answers.spent, answers.spent, 80))
        self.assertEqual(Answers(study="乙").spent, 0)

    def test_changes_too_dear_to_verify_are_sent_back(self):
        """问得越多分越高：不看花费的话，第一个想法就会把钱花光，复验做不完。每次提问 1 元。"""
        self.model |= {"prices": {"input": 100_000, "cached": 0, "output": 200_000}, "calls": 9, "budget": 40}
        plan, files = self.plan("0", task=MORE_IS_BETTER, more={
            "by_item": True, "ideas": 2, "screen_seeds": 1, "test_seeds": 3, "lean_seeds": 1, "workers": 1})
        told, sizes = [], iter((8, 2, 7, 6))  # 每次提的改动要问几句

        def propose(plan, files, history, broken, on_call):
            told.append((plan["afford"]["now"], round(plan["afford"]["most"]), broken and broken["error"]))
            return {"idea": "多问几句", "files": {"agent.py": self.agent(*map(str, range(next(sizes))))}}
        with TemporaryDirectory() as directory:
            journal = Journal(Path(directory) / "db.sqlite3")
            with self.assertRaisesRegex(OSError, "上限 6 不够：.+连一个改动都复验不完"):
                explore(journal, plan | {"model": plan["model"] | {"budget": 6}}, files, propose=propose, isolated=False)
            self.assertEqual(told, [])
            study = explore(journal, study_id=journal.list_campaigns()[0]["id"], propose=propose, budget=40)
            view = overview(journal, study)
        self.assertEqual([(i["outcome"], i["repaired"]) for i in view["ideas"]], [(KEPT, True), (COSTLY, True)])
        self.assertEqual([t[:2] for t in told], [(1000, 5000), (1000, 5000), (2000, 3667), (2000, 3667)])
        self.assertIn("每千题约花 8000，上限是 5000", told[1][2])
        self.assertLessEqual(view["paid"], 40)
        self.assertEqual(view["whole"]["looks"][-1]["items"], 3)  # 钱够，复验做完了

    def test_audit_says_early_when_the_budget_will_not_last(self):
        self.model |= {"prices": {"input": 100_000, "cached": 0, "output": 200_000}, "budget": 5}
        plan, files = self.plan("甲", more={"by_item": True, "test_seeds": 9, "workers": 1})
        commits, said = [{"id": "abc1234", "title": "换个问法", "files": {"agent.py": self.agent("乙")}}], []
        with TemporaryDirectory() as directory, self.assertRaisesRegex(OSError, "到了上限 5"):
            explore(Journal(Path(directory) / "db.sqlite3"), plan, files, isolated=False, commits=commits, tell=said.append)
        self.assertEqual([line for line in said if line.startswith("注意")], [
            "注意：题全部答完最多还要花约 16，上限只剩 3，可能做到一半就停。停下后可以用 resume --budget 提高上限接着跑"])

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
            self.assertEqual(post(window, ["不是对象"]), 400)
        self.assertEqual(len(self.upstream.asked), 1)

    def test_streaming_code_gets_the_same_answer_in_pieces(self):
        hello = {"messages": [{"role": "user", "content": "你好"}]}

        def ask(window, body):
            env = window.env()
            request = Request(env["OPENAI_BASE_URL"] + "/chat/completions", json.dumps(body).encode(), {"Authorization": "Bearer " + env["OPENAI_API_KEY"]})
            with urlopen(request, timeout=10) as response:
                return response.headers["Content-Type"], response.read().decode()
        answers = Answers()
        with Gate(self.model, "real-key", answers, "x") as window:
            kind, text = ask(window, hello | {"stream": True, "stream_options": {"include_usage": True}})
        parts = [line.removeprefix("data: ") for line in text.split("\n\n") if line]
        self.assertEqual((kind, parts[-1]), ("text/event-stream", "[DONE]"))
        first, last, usage = map(json.loads, parts[:-1])
        self.assertEqual((first["choices"][0]["delta"]["content"], last["choices"][0]["finish_reason"]), ("1", "stop"))
        self.assertEqual(usage["usage"]["prompt_tokens"], 10)
        with Gate(self.model, "real-key", answers, "x") as window:  # 改成不用流式，问的还是同一句，回答共用
            self.assertEqual(json.loads(ask(window, hello)[1])["choices"][0]["message"]["content"], "1")
        self.assertEqual((len(self.upstream.asked), "stream" in self.upstream.asked[0][1]), (1, False))

    def test_why_the_window_refused_is_told(self):
        plan, files = self.plan("甲")
        wrong = {"agent.py": files["agent.py"].replace("/chat/completions", "/embeddings")}
        row = run_once(plan, wrong, "dev", 0, False, Answers())
        self.assertIn("只支持 /chat/completions，不支持 /embeddings", row["error"])
        self.assertRegex(explain(plan, row["error"]), "HTTP Error 404.+问模型时被拒绝：.+不支持 /embeddings。向量可以事先算好")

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
