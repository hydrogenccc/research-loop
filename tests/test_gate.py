import json
import os
import threading
import time
import unittest
from array import array
from base64 import b64decode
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
from research_loop.plan import check_model, load_plan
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


# 假的 openai 库，用法和真的一样
OPENAI = """
import json
from urllib.request import Request, urlopen
class OpenAI:
    def __init__(self, *, base_url=None, api_key=None):
        self.base_url, self.api_key = base_url, api_key
    def post(self, path, **body):
        head = {"Authorization": "Bearer " + self.api_key}
        with urlopen(Request(self.base_url + path, json.dumps(body).encode(), head), timeout=20) as reply:
            return json.load(reply)
"""
HARD_CODED = """
import json, os, sys
from openai import OpenAI
chat = OpenAI(base_url="https://api.deepseek.com", api_key=os.environ["FAKE_KEY"])
vectors = OpenAI(base_url="https://api.siliconflow.cn/v1", api_key=os.environ["VECTOR_KEY"])
said = chat.post("/chat/completions", model="small", messages=[])["choices"][0]["message"]["content"]
found = [row["embedding"] for row in vectors.post("/embeddings", model="bge", input=["甲乙"])["data"]]
open(sys.argv[2] + "/said.json", "w").write(json.dumps([said, found]))
"""


class Upstream(BaseHTTPRequestHandler):
    """假的模型服务：第几次被问到，就回答几。"""
    def do_POST(self):
        server = self.server
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        with server.lock:
            server.asked.append((self.headers["Authorization"], body))
            count = len(server.asked)
        reply, status = {"choices": [{"message": {"content": str(count)}}],
                         "usage": {"prompt_tokens": 10, "completion_tokens": 2, "prompt_cache_hit_tokens": 4}}, server.status
        if body.get("max_tokens") == 1:  # 先思考的模型，还没开口就到了长度上限
            reply["choices"] = [{"message": {"content": "", "reasoning_content": "想"}, "finish_reason": "length"}]
        if self.path.endswith("/embeddings"):  # 一次最多收 3 段；向量的第一个数是文字的长度。故意倒着返回
            texts = body["input"]
            reply = {"data": [{"index": i, "embedding": [len(t), 0.5]} for i, t in enumerate(texts)][::-1], "usage": {"prompt_tokens": 100 * len(texts)}}
            status = 400 if len(texts) > 3 or any("太长" in t for t in texts) else status
            time.sleep(server.slow)
        if self.path.endswith(("/rerank", "/reranks")):  # 分数是文字的长度，从高到低返回。/reranks 那家不说用了多少 token
            ranked = sorted(enumerate(body["documents"]), key=lambda one: -len(one[1]))
            reply = {"path": self.path, "results": [{"index": i, "relevance_score": len(text)} for i, text in ranked]}
            reply |= {"usage": {"total_tokens": 50}} if self.path.endswith("rerank") else {}
        self.send_response(status)
        self.end_headers()
        self.wfile.write(json.dumps(reply if status == 200 else {"error": "余额不足"}).encode())

    def log_message(self, *_):
        pass


class GateTest(unittest.TestCase):
    def setUp(self):
        self.upstream = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
        self.upstream.lock, self.upstream.asked, self.upstream.status, self.upstream.slow = threading.Lock(), [], 200, 0
        threading.Thread(target=self.upstream.serve_forever, args=(0.05,), daemon=True).start()
        self.addCleanup(self.upstream.server_close)
        self.addCleanup(self.upstream.shutdown)
        environment = patch.dict(os.environ, {"FAKE_KEY": "real-key", "VECTOR_KEY": "real-key-2", "RESEARCH_MODEL_ENV": "", "NO_PROXY": "127.0.0.1"})
        environment.start()
        self.addCleanup(environment.stop)
        self.model = {"name": "small", "calls": 5, "key": "FAKE_KEY", "url": f"http://127.0.0.1:{self.upstream.server_port}",
                      "options": {"max_tokens": 9}}
        self.vectors = {"name": "bge", "key": "VECTOR_KEY", "url": self.model["url"] + "/v1", "price": 10_000}  # 每段 100 个 token，正好 1 元

    def embedded(self):
        """真的送去算过的每一批文字。"""
        return [body["input"] for _, body in self.upstream.asked if "input" in body]

    def agent(self, *questions):
        return f"QUESTIONS, PORT = {list(questions)!r}, {self.upstream.server_port}" + AGENT

    def plan(self, *questions, more={}, task=TASK, extra={}):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        (root / "task.py").write_text(task, encoding="utf-8")
        for name, text in ({"agent.py": self.agent(*questions)} | extra).items():
            (root / name).parent.mkdir(exist_ok=True)
            (root / name).write_text(text, encoding="utf-8")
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
        self.assertEqual(row["model"], {"calls": 1, "reused": 0, "input": 10, "cached": 4, "output": 2, "paid": 0, "vectors": 0, "ranks": 0})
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
            with Gate(self.model, answers, name) as window:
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
        self.assertEqual([t[:2] for t in told], [(1000, 4375), (1000, 4375), (2000, 3143), (2000, 3143)])
        self.assertIn("每千题约花 8000，上限是 4375", told[1][2])
        self.assertLessEqual(view["paid"], 40)
        self.assertEqual(view["whole"]["looks"][-1]["items"], 3)  # 钱够，复验做完了

    def test_money_is_kept_for_embedding_the_documents_again(self):
        """知识库换一种切法，就要全部重新算一遍向量。每个想法都可能这样做，所以要先把这笔钱留出来。"""
        self.model |= {"prices": {"input": 100_000, "cached": 0, "output": 200_000}, "budget": 40, "embedding": self.vectors}
        code = self.agent("0") + "body = json.dumps({'input': ['甲', '乙']}).encode()\n" \
            "urlopen(Request(os.environ['OPENAI_BASE_URL'] + '/embeddings', body, {'Authorization': 'Bearer ' + os.environ['OPENAI_API_KEY']}))\n"
        plan, _ = self.plan(extra={"agent.py": code}, more={"by_item": True, "ideas": 2, "screen_seeds": 1, "test_seeds": 3, "lean_seeds": 1, "workers": 1})
        told = []

        def propose(plan, *_):
            told.append(plan["afford"])
            return {"idea": "没用", "files": {"agent.py": code + "#\n"}}
        with TemporaryDirectory() as directory:
            explore(Journal(Path(directory) / "db.sqlite3"), plan, {"agent.py": code}, propose=propose, isolated=False)
        # 花了 3 元（问一句 1 元，两段向量 2 元）；两个想法各留 2 元算向量，再留 4 元复验现在这版，剩下的平分给 8 道题
        self.assertEqual((told[0]["now"], round(told[0]["most"])), (1000, round(1000 * (40 - 3 - 4 - 4) / 8)))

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
        with Gate(self.model, Answers(), "x") as window:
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
        with Gate(self.model, answers, "x") as window:
            kind, text = ask(window, hello | {"stream": True, "stream_options": {"include_usage": True}})
        parts = [line.removeprefix("data: ") for line in text.split("\n\n") if line]
        self.assertEqual((kind, parts[-1]), ("text/event-stream", "[DONE]"))
        first, last, usage = map(json.loads, parts[:-1])
        self.assertEqual((first["choices"][0]["delta"]["content"], last["choices"][0]["finish_reason"]), ("1", "stop"))
        self.assertEqual(usage["usage"]["prompt_tokens"], 10)
        with Gate(self.model, answers, "x") as window:  # 改成不用流式，问的还是同一句，回答共用
            self.assertEqual(json.loads(ask(window, hello)[1])["choices"][0]["message"]["content"], "1")
        self.assertEqual((len(self.upstream.asked), "stream" in self.upstream.asked[0][1]), (1, False))

    def test_why_the_window_refused_is_told(self):
        plan, files = self.plan("甲")
        for path, why in (("/rerank", "计划里没有写重排模型。在 model 里加上 rerank 就能用"), ("/images", "只支持 /chat/completions、/embeddings 和 /rerank，不支持 /images"),
                          ("/embeddings", "计划里没有写向量模型。在 model 里加上 embedding 就能用")):
            row = run_once(plan, {"agent.py": files["agent.py"].replace("/chat/completions", path)}, "dev", 0, False, Answers())
            self.assertRegex(explain(plan, row["error"]), f"HTTP Error 404.+问模型时被拒绝：.*{why}")

    def test_each_text_is_embedded_once_and_split_to_what_the_service_takes(self):
        answers, model = Answers(study="甲"), self.model | {"embedding": self.vectors}
        texts = ["一", "二二", "三三三", "四" * 4, "五" * 5, "六" * 6, "七" * 7, "一"]
        with Gate(model, answers, ["dev", 0]) as window:
            status, reply = window.embed({"input": texts})
            self.assertEqual((status, [row["embedding"] for row in reply["data"]]), (200, [[len(t), 0.5] for t in texts]))
            self.assertEqual((window.used["paid"], window.used["vectors"], window.used["calls"]), (7, 7, 0))  # 重复的那段不另花钱
        self.assertEqual([len(part) for part in self.embedded()], [7, 4, 2, 2, 2, 1])  # 7 段、4 段都嫌多，之后每次最多 2 段
        self.upstream.asked.clear()
        with Gate(model, answers, ["test", 5]) as window:  # 换一批题、换一版代码、换一种编码，算过的都不再算
            status, reply = window.embed({"input": ["七" * 7, "新的", "一"], "encoding_format": "base64", "model": "bge"})
            self.assertEqual([array("f", b64decode(row["embedding"])).tolist() for row in reply["data"]], [[7, 0.5], [2, 0.5], [1, 0.5]])
            self.assertEqual(window.used["paid"], 1)
            self.assertEqual(window.embed({"input": "新的"})[1]["data"][0]["embedding"], [2, 0.5])  # 只给一段文字
            self.assertEqual(window.embed({"input": ["新的"], "model": "big"})[0], 403)
            self.assertEqual(window.embed({"input": []})[0], 400)
            self.assertEqual(window.embed({"input": ["新的"], "dimensions": 1})[0], 200)  # 换了维度就不是同一个向量
        self.assertEqual(self.embedded(), [["新的"], ["新的"]])
        self.assertEqual((answers.spent, self.upstream.asked[0][0]), (9, "Bearer real-key-2"))

    def test_a_text_the_service_refuses_is_not_blamed_on_other_versions(self):
        answers, self.upstream.slow = Answers(), 0.2
        with Gate({"embedding": self.vectors}, answers, "x") as bad, Gate({"embedding": self.vectors}, answers, "x") as good:
            said = []
            first = threading.Thread(target=lambda: said.append(bad.embed({"input": ["太长了", "甲", "乙"]})))
            first.start()
            while not self.upstream.asked:
                time.sleep(0.01)
            status, reply = good.embed({"input": ["甲", "乙"]})  # 这两段正由另一边在问，另一边会失败
            first.join()
        self.assertEqual((status, [row["embedding"][0] for row in reply["data"]]), (200, [1, 1]))
        self.assertEqual((said[0][0], bad.trouble, good.trouble), (400, None, None))
        self.assertIn("这段文字的开头是 '太长了'", said[0][1])

    def test_vectors_share_the_budget(self):
        model = self.model | {"embedding": self.vectors, "prices": {"input": 100_000, "cached": 0, "output": 200_000}, "budget": 5}
        with Gate(model, Answers(study="甲", most=5), "x") as window:
            self.assertEqual(window.embed({"input": ["甲", "乙乙", "丙丙丙"]})[0], 200)
            self.assertEqual([window.answer({"messages": [str(i)]})[0] for i in range(3)], [200, 200, 502])
            self.assertEqual(window.embed({"input": ["丁"]})[0], 502)
            self.assertEqual(window.embed({"input": ["甲"]})[0], 200)  # 算过的不花钱
            self.assertIn("已经花了 5，到了上限 5", window.trouble)

    def test_the_same_ranking_is_paid_once(self):
        ranks = {"name": "ranker", "url": self.model["url"], "key": "VECTOR_KEY", "price": 20_000}
        ask = {"query": "问", "documents": ["甲", "乙乙乙", "丙丙"]}
        with Gate(self.model | {"rerank": ranks}, Answers(), "x") as window:
            for _ in range(2):
                status, reply = window.rerank(ask)
                self.assertEqual((status, [row["index"] for row in reply["results"]]), (200, [1, 2, 0]))
            self.assertEqual((window.used["paid"], window.used["ranks"]), (1, 2))  # 真花一次；比较每版费用时按问了两次算
            self.assertEqual([key for key, _ in self.upstream.asked], ["Bearer real-key-2"])
            self.assertEqual([window.rerank(ask | more)[0] for more in ({"documents": []}, {"model": "别的"})], [400, 403])
        with Gate({"rerank": ranks | {"url": self.model["url"] + "/v2/reranks"}}, Answers(), "x") as window:
            self.assertEqual(window.rerank(ask)[1]["path"], "/v2/reranks")
            self.assertAlmostEqual(window.used["paid"], 0.18)  # 没说用了多少 token，按 9 个字算
            self.assertEqual((window.env()["OPENAI_RERANK_MODEL"], window.answer({"messages": []})[0]), ("ranker", 404))

    def test_keys_only_go_where_the_plan_says(self):
        """没写 key 就不带密钥。原来会把 DeepSeek 的密钥发给计划里写的别家服务。"""
        with patch.dict(os.environ, {"DEEPSEEK_API_KEY": "deepseek-key"}):
            model = {"name": "small", "calls": 5, "url": self.model["url"], "embedding": {"name": "bge"}}  # 没写地址，就和对话用同一家
            with Gate(model, Answers(), "x") as window:
                self.assertEqual(window.answer({"messages": []})[0], 200)
                self.assertEqual(window.embed({"input": "甲"})[0], 200)
                self.assertNotIn("DEEPSEEK_API_KEY", window.env())
            self.assertEqual([key for key, _ in self.upstream.asked], [None, None])
            with Gate({"name": "deepseek-flash", "calls": 1, "embedding": self.vectors}, Answers(), "x") as window:
                env = window.env()
            self.assertEqual({env["DEEPSEEK_API_KEY"], env["VECTOR_KEY"], env["OPENAI_API_KEY"]}, {window.token})
            self.assertEqual((env["OPENAI_MODEL"], env["OPENAI_EMBEDDING_MODEL"]), ("deepseek-flash", "bge"))

    @unittest.skipUnless(sandbox.available(), "这台电脑没有可用的隔离环境")
    def test_addresses_written_in_the_code_are_sent_to_the_window(self):
        """真实项目常这样写：对话一家、向量一家，地址写死，密钥从各自的环境变量里拿。"""
        self.model["embedding"] = self.vectors
        plan, files = self.plan(more={"readable": ["openai"]}, extra={"openai/__init__.py": OPENAI})
        row = run_once(plan, {"agent.py": HARD_CODED}, "dev", 0)
        self.assertEqual(row["status"], "ok", row.get("error"))
        self.assertEqual(json.loads(row["notes"]), ["1", [[2, 0.5]]])
        self.assertEqual([key for key, _ in self.upstream.asked], ["Bearer real-key", "Bearer real-key-2"])

    def test_mistakes_about_the_vector_model_are_explained(self):
        for embedding, budget, why in (
                ({"name": "bge"}, None, "默认的 DeepSeek 没有向量接口"), ({"url": "http://x"}, None, "要有 name"),
                ({"name": "bge", "url": "http://x", "size": 3}, None, "字段只能是"), ({"name": "bge", "url": "http://x", "price": -1}, None, "price 写得不对"),
                ({"name": "bge", "url": "http://x"}, 5, "embedding 里就要写 price")):
            with self.assertRaisesRegex(StudyError, why):
                check_model({"embedding": embedding} | ({"budget": budget} if budget else {}))
        with self.assertRaisesRegex(StudyError, "默认的 DeepSeek 没有重排接口"):
            check_model({"name": "deepseek-flash", "calls": 1, "rerank": {"name": "ranker"}})
        for model in ({}, {"rerank": {"name": "ranker", "url": "http://x"}}, {"embedding": {"name": "bge", "url": "http://x", "price": 0}, "budget": 1}, {"name": "a", "calls": 1, "url": "http://x", "embedding": {"name": "b"}}):
            check_model(model)
        for model in ({"name": "a"}, {"calls": 3}, {"budget": 3}, {"name": "a", "calls": 0}, {"calls": 3, "embedding": {"name": "bge", "url": "http://x"}}):
            with self.assertRaises(StudyError):
                check_model(model)

    def test_many_questions_at_once(self):
        with Gate(self.model | {"calls": 200}, Answers(), "x") as window:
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
