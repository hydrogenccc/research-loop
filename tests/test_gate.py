"""隔离环境里问模型、用工具的小窗口。"""

import json
import os
import threading
import time
import unittest
from array import array
from base64 import b64decode
from contextlib import chdir
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from helpers import PLAN, Served

from research_loop import AuditError, gate, sandbox
from research_loop.gate import Gate
from research_loop.services import (
    CHAT,
    MESSAGES,
    RESPONSES,
    check_model,
    check_tools,
    key_for,
)
from research_loop.store import Purse

# 每批只有一道题。代码把想说的话写进 said.json，打分程序放在报错里带回来。
TASK = """
import json, sys
from pathlib import Path
if sys.argv[1] == "prepare":
    Path(sys.argv[2], "x.txt").write_text(sys.argv[4])
else:
    print(json.dumps({"items": {"0": 1}, "sample": Path(sys.argv[3], "said.json").read_text()}))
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
# 真实项目常这样写：对话一家、向量一家、搜索一家，地址写死，密钥从各自的环境变量里拿
HARD_CODED = """
import json, os, sys
from urllib.request import Request, urlopen
def post(url, key, body):
    with urlopen(Request(url, json.dumps(body).encode(), {"Authorization": "Bearer " + os.environ[key]}), timeout=20) as reply:
        return json.load(reply)
said = post("https://api.deepseek.com/chat/completions", "FAKE_KEY", {"model": "small", "messages": []})["choices"][0]["message"]["content"]
found = post("https://api.siliconflow.cn/v1/embeddings", "VECTOR_KEY", {"model": "bge", "input": ["甲乙"]})["data"][0]["embedding"]
with urlopen("SEARCH/v2/find?q=1&key=" + os.environ["VECTOR_KEY"], timeout=20) as reply:
    searched = json.load(reply)
open(sys.argv[2] + "/said.json", "w").write(json.dumps([said, found, searched["第几次"]]))
"""
HELLO = {"messages": [{"role": "user", "content": "你好"}]}


class WindowTest(Served):
    def window(self, model=None, store=None, purse=None, scope=0, tools=None):
        store = store or self.store
        return Gate(self.model if model is None else model, tools or {}, store, purse or Purse(store), scope)

    def agent(self, *questions):
        return f"QUESTIONS, PORT = {list(questions)!r}, {self.upstream.server_port}" + AGENT

    def begin(self, *questions, files=None, **more):
        self.save("起点", {"task.py": TASK, "agent.py": "", "plan.json": PLAN | {"batches": 3, "model": self.model} | more})
        self.start()
        self.save("改一下", {"agent.py": self.agent(*questions)} | (files or {}))

    def post(self, window, body, path=CHAT, token=None, raw=False, method="POST", base=None):
        """像代码那样从外面敲窗口的门，返回 (状态码, 回答)。"""
        env = window.env()
        request = Request((base or env["OPENAI_BASE_URL"]) + path, json.dumps(body).encode() if body is not None else None,
                          {"Authorization": "Bearer " + (token or env["OPENAI_API_KEY"])}, method=method)
        try:
            with urlopen(request, timeout=20) as reply:
                text = reply.read().decode()
                return reply.status, text if raw else json.loads(text)
        except HTTPError as error:
            with error:
                return error.code, error.read().decode() if raw else json.loads(error.read())["error"]["message"]

    # ---------- 规矩 ----------

    @unittest.skipUnless(sandbox.available(), "这台电脑没有可用的隔离环境")
    def test_isolated_code_can_ask_the_model_and_nothing_else(self):
        self.begin("你好")
        row = self.once(isolated=True)
        self.assertEqual(row["status"], "ok", row.get("error"))
        self.assertEqual(json.loads(row["sample"]), [["1"], "连不上", False])
        self.assertEqual(row["model"], {"calls": 1, "reused": 0, "input": 10, "cached": 4, "output": 2, "paid": 0, "vectors": 0, "ranks": 0, "tools": 0})
        asked = self.upstream.asked[0]
        self.assertEqual((asked["key"], asked["body"]["model"], asked["body"]["max_tokens"]), ("Bearer real-key", "small", 9))

    def test_rules(self):
        with self.window() as window:
            self.assertEqual(self.post(window, HELLO)[0], 200)
            self.assertEqual(self.post(window, HELLO, token="6162")[0], 401)
            self.assertEqual(self.post(window, HELLO | {"model": "big"})[0], 403)
            self.assertEqual(self.post(window, ["不是对象"])[0], 400)
            for path, why in (("/files", "三种对话接口"), ("/rerank", "在 model 里加上 rerank 就能用"), ("/embeddings", "在 model 里加上 embedding 就能用")):
                status, said = self.post(window, HELLO, path)
                self.assertEqual(status, 404)
                self.assertIn(why, said)
            self.assertEqual(window.refused, "密钥不对")
        self.assertEqual(len(self.upstream.asked), 1)

    def test_too_many_calls_count_against_the_code(self):
        self.model["calls"] = 2
        self.begin("甲", "乙", "丙")
        row = self.once()
        self.assertEqual((row["status"], row["over"]), ("failed", 1))
        self.assertIn("这次运行最多问 2 次模型，已经用完", row["error"])

    def test_outage_is_not_blamed_on_the_code(self):
        self.begin("甲")
        self.upstream.status = 402
        with self.assertRaisesRegex(OSError, "模型服务不接受请求：HTTP 402"):
            self.once()
        self.upstream.status = 503
        with patch.object(gate, "WAITS", (0, 0)), self.assertRaisesRegex(OSError, "一直没有正常回答"):
            self.once()
        self.assertEqual(len(self.upstream.asked), 1 + 3)
        self.upstream.status = 200
        self.assertEqual(json.loads(self.once()["sample"])[0], ["5"])  # 出故障的那几次不会被当成回答记下来

    def test_keys_only_go_where_the_plan_says(self):
        """没写 key 就不带密钥，免得把 DeepSeek 的密钥发给别家。"""
        with patch.dict("os.environ", {"DEEPSEEK_API_KEY": "deepseek-key"}):
            with self.window({"name": "small", "calls": 5, "url": self.url, "embedding": {"name": "bge"}}) as window:  # 向量没写地址，就和对话用同一家
                self.assertEqual(window.talk(CHAT, HELLO, {})[0], 200)
                self.assertEqual(window.embed({"input": "甲"}, {})[0], 200)
                self.assertNotIn("DEEPSEEK_API_KEY", window.env())
            self.assertEqual([one["key"] for one in self.upstream.asked], [None, None])
            with self.window({"name": "deepseek-flash", "calls": 1, "embedding": self.vectors}) as window:
                env = window.env()
            self.assertEqual({env["DEEPSEEK_API_KEY"], env["VECTOR_KEY"], env["OPENAI_API_KEY"]}, {window.token})
            self.assertEqual((env["OPENAI_MODEL"], env["OPENAI_EMBEDDING_MODEL"]), ("deepseek-flash", "bge"))

    @unittest.skipUnless(sandbox.available(), "这台电脑没有可用的隔离环境")
    def test_keys_are_found_in_the_env_file_of_the_current_folder(self):
        with TemporaryDirectory() as place, chdir(place), patch.dict(os.environ):
            os.environ.pop("DEEPSEEK_API_KEY", None)
            with self.assertRaisesRegex(OSError, "在当前文件夹的 .env 里写一行 DEEPSEEK_API_KEY=你的密钥"):
                key_for({"name": "small"})
            Path(".env").write_text("DEEPSEEK_API_KEY=in-the-folder\n")
            Path("other.env").write_text("DEEPSEEK_API_KEY=named\n")
            found = [key_for({"name": "small"})]
            for name, value in (("DEEPSEEK_API_KEY", "set"), ("RESEARCH_MODEL_ENV", "other.env")):
                os.environ[name] = value
                found.append(key_for({"name": "small"}))
        self.assertEqual(found, ["in-the-folder", "set", "named"])

    def test_addresses_written_in_the_code_are_sent_to_the_window(self):
        self.model["embedding"] = self.vectors
        self.begin(files={"agent.py": HARD_CODED.replace("SEARCH", self.url)}, tools={"find": {"url": self.url + "/v2", "key": "VECTOR_KEY"}})
        row = self.once(isolated=True)
        self.assertEqual(row["status"], "ok", row.get("error"))
        self.assertEqual(json.loads(row["sample"]), ["1", [2, 0.5], 1])
        self.assertEqual([one["key"] for one in self.upstream.asked[:2]], ["Bearer real-key", "Bearer real-key-2"])
        self.assertEqual(self.upstream.asked[2]["path"], "/v2/find?q=1&key=real-key-2")  # 代码手里只有临时口令，出门前才换成真的

    def test_many_questions_at_once(self):
        with self.window(self.model | {"calls": 200}) as window:
            results = []
            threads = [threading.Thread(target=lambda i=i: results.append(self.post(window, {"messages": [{"role": "user", "content": str(i % 50)}]})[0])) for i in range(150)]
            [one.start() for one in threads]
            [one.join() for one in threads]
        self.assertEqual(results, [200] * 150)

    # ---------- 同一问只付一次 ----------

    def test_same_question_is_paid_once_across_versions(self):
        self.begin("甲", "甲", "乙")
        said = [json.loads(self.once()["sample"])[0], json.loads(self.once(files={"agent.py": self.agent("甲", "甲", "丙")})["sample"])[0]]
        # 一次运行里问两遍同一句，是两个回答；换一版代码再问，拿到的还是那两个
        self.assertEqual(said, [["1", "2", "3"], ["1", "2", "4"]])
        self.once(batch=1)  # 换一批题就重新问
        self.assertEqual(len(self.upstream.asked), 7)

    def test_the_order_of_fields_inside_a_question_matters(self):
        """格式要求里先写理由再写答案，和先写答案再写理由，模型答的不一样，不能当成同一个提问。最外层的先后没有区别。"""
        def asking(*fields):
            return HELLO | {"response_format": {"type": "json_schema", "schema": {"properties": {name: {"type": "string"} for name in fields}}}}
        with self.window() as window:
            first = window.talk(CHAT, asking("理由", "答案"), {})[1]
        with self.window() as window:
            self.assertNotEqual(window.talk(CHAT, asking("答案", "理由"), {})[1], first)
        with self.window() as window:
            self.assertEqual(window.talk(CHAT, dict(reversed(asking("理由", "答案").items())), {})[1], first)
        self.assertEqual(len(self.upstream.asked), 2)

    # ---------- 三种对话接口 ----------

    def test_three_kinds_of_conversation(self):
        for path, body, get in ((CHAT, HELLO, lambda r: r["choices"][0]["message"]["content"]), (RESPONSES, {"input": "你好"}, lambda r: r["output"][0]["content"][0]["text"]),
                                (MESSAGES, HELLO | {"max_tokens": 5}, lambda r: r["content"][0]["text"])):
            with self.subTest(path), self.window() as window:
                status, reply = self.post(window, body, path)
                self.assertEqual((status, get(reply)), (200, "1"))
                self.assertEqual({name: window.used[name] for name in ("calls", "input", "cached", "output")}, {"calls": 1, "input": 10, "cached": 4, "output": 2})
        self.assertEqual([one["key"] for one in self.upstream.asked], ["Bearer real-key", "Bearer real-key", "real-key"])  # 第三种用 x-api-key

    def test_streaming_code_gets_the_same_answer_in_pieces(self):
        def events(window, body, path):
            text = self.post(window, body | {"stream": True}, path, raw=True)[1]
            return [json.loads(line.removeprefix("data: ")) for line in text.splitlines() if line.startswith("data: {")], text
        with self.window() as window:
            (first, last, usage), text = events(window, HELLO | {"stream_options": {"include_usage": True}}, CHAT)
            self.assertEqual((first["choices"][0]["delta"]["content"], last["choices"][0]["finish_reason"], usage["usage"]["prompt_tokens"]), ("1", "stop", 10))
            self.assertTrue(text.endswith("data: [DONE]\n\n"))
            got, text = events(window, HELLO | {"max_tokens": 5}, MESSAGES)
            self.assertEqual([one["type"] for one in got], ["message_start", "content_block_start", "content_block_delta", "content_block_stop", "message_delta", "message_stop"])
            self.assertEqual((got[2]["delta"]["text"], got[4]["usage"]["output_tokens"], text.count("event: ")), ("1", 2, 6))
            got, _ = events(window, {"input": "你好"}, RESPONSES)
            self.assertEqual((got[0]["type"], got[-1]["type"], got[-1]["response"]["output"][0]["content"][0]["text"]), ("response.created", "response.completed", "1"))
            self.assertEqual("".join(one["delta"] for one in got if one["type"] == "response.output_text.delta"), "1")
            self.assertEqual([one["sequence_number"] for one in got], list(range(len(got))))
        with self.window() as window:  # 改成不用流式，问的还是同一句，回答共用
            self.assertEqual(window.talk(CHAT, HELLO, {})[1]["choices"][0]["message"]["content"], "1")
        self.assertEqual((len(self.upstream.asked), any("stream" in one["body"] for one in self.upstream.asked)), (3, False))

    # ---------- 花费 ----------

    def test_runs_going_at_the_same_time_never_go_over_the_budget(self):
        self.model |= {"prices": self.prices, "calls": 50, "options": {"max_tokens": 2}}
        purse, results = Purse(self.store, "甲", 10), []

        def run(name):
            with self.window(purse=purse, scope=name) as window:
                results.extend(window.talk(CHAT, {"messages": [{"role": "user", "content": str(i)}]}, {})[0] for i in range(20))
        threads = [threading.Thread(target=run, args=(n,)) for n in range(4)]
        [one.start() for one in threads]
        [one.join() for one in threads]
        self.assertEqual((results.count(200), len(self.upstream.asked), len(results)), (purse.spent, purse.spent, 80))
        self.assertLessEqual(purse.spent, 10)
        self.assertGreater(purse.spent, 0)
        self.assertEqual(Purse(self.store, "乙").spent, 0)

    def test_spending_stops_at_the_budget_and_can_go_on(self):
        self.model |= {"prices": {"input": 0, "cached": 0, "output": 500_000}, "options": {"max_tokens": 2}}  # 每次提问正好 1 元
        self.save("起点", {"task.py": TASK, "agent.py": self.agent("甲", "乙"), "plan.json": PLAN | {"batches": 3, "model": self.model | {"budget": 20}, "workers": 1}})
        self.start()
        self.save("少问一句", {"agent.py": self.agent("乙")})  # 剩下那句和原来的一样，不另花钱
        with self.assertRaisesRegex(OSError, "加上 --budget 写一个更高的上限，再跑一次同样的命令"):
            self.audit(budget=3)
        self.assertIn("可能做到一半就停。停下以后，加 --budget 写一个更高的上限", "".join(self.said))
        report = self.audit(budget=99)
        self.assertEqual((report.spent, len(self.upstream.asked)), (6, 6))
        self.assertEqual([one.price for one in report.versions], [2000, 1000])
        self.assertEqual((report.versions[1].dearer, report.dearer), (.5, 1))
        self.said.clear()
        self.audit(budget=1)  # 都答过了，上限写得比花掉的还低也不碍事，更不该说“只剩 -5”
        self.assertNotIn("上限", "".join(self.said))

    # ---------- 向量和重排 ----------

    def test_each_text_is_embedded_once_and_split_to_what_the_service_takes(self):
        model, texts = self.model | {"embedding": self.vectors}, ["一", "二二", "三三三", "四" * 4, "五" * 5, "六" * 6, "七" * 7, "一"]
        purse = Purse(self.store, "甲")
        with self.window(model, purse=purse) as window:
            status, reply = window.embed({"input": texts}, {})
            self.assertEqual((status, [row["embedding"] for row in reply["data"]]), (200, [[len(t), 0.5] for t in texts]))
            self.assertEqual((window.used["paid"], window.used["vectors"], window.used["calls"]), (7, 7, 0))  # 重复的那段不另花钱
        self.assertEqual([len(body["input"]) for body in self.asked("/embeddings")], [7, 4, 2, 2, 2, 1])  # 7 段、4 段都嫌多，之后每次最多 2 段
        self.upstream.asked.clear()
        with self.window(model, purse=purse, scope=5) as window:  # 换一批题、换一种编码，算过的都不再算
            status, reply = window.embed({"input": ["七" * 7, "新的", "一"], "encoding_format": "base64", "model": "bge"}, {})
            self.assertEqual([array("f", b64decode(row["embedding"])).tolist() for row in reply["data"]], [[7, 0.5], [2, 0.5], [1, 0.5]])
            self.assertEqual(window.used["paid"], 1)
            self.assertEqual(window.embed({"input": "新的"}, {})[1]["data"][0]["embedding"], [2, 0.5])  # 只给一段文字
            self.assertEqual([window.embed(body, {})[0] for body in ({"input": ["新的"], "model": "big"}, {"input": []}, {"input": ["新的"], "dimensions": 1})], [403, 400, 200])
        self.assertEqual([body["input"] for body in self.asked("/embeddings")], [["新的"], ["新的"]])  # 换了维度就不是同一个向量
        self.assertEqual((purse.spent, self.upstream.asked[0]["key"]), (9, "Bearer real-key-2"))

    def test_a_text_the_service_refuses_is_not_blamed_on_other_versions(self):
        self.upstream.slow = 0.2
        with self.window({"embedding": self.vectors}) as bad, self.window({"embedding": self.vectors}) as good:
            said = []
            first = threading.Thread(target=lambda: said.append(bad.embed({"input": ["太长了", "甲", "乙"]}, {})))
            first.start()
            while not self.upstream.asked:
                time.sleep(0.01)
            status, reply = good.embed({"input": ["甲", "乙"]}, {})  # 这两段正由另一边在问，另一边会失败
            first.join()
        self.assertEqual((status, [row["embedding"][0] for row in reply["data"]]), (200, [1, 1]))
        self.assertEqual((said[0][0], bad.trouble, good.trouble), (400, None, None))
        self.assertIn("这段文字的开头是 '太长了'", said[0][1])

    def test_the_same_ranking_is_paid_once(self):
        ranks, ask = {"name": "ranker", "url": self.url, "key": "VECTOR_KEY", "price": 20_000}, {"query": "问", "documents": ["甲", "乙乙乙", "丙丙"]}
        with self.window(self.model | {"rerank": ranks}) as window:
            for _ in range(2):
                status, reply = window.rerank(ask, {})
                self.assertEqual((status, [row["index"] for row in reply["results"]]), (200, [1, 2, 0]))
            self.assertEqual((window.used["paid"], window.used["ranks"]), (1, 2))  # 真花一次；比较每版费用时按问了两次算
            self.assertEqual([one["key"] for one in self.upstream.asked], ["Bearer real-key-2"])
            self.assertEqual([window.rerank(ask | more, {})[0] for more in ({"documents": []}, {"model": "别的"})], [400, 403])
        with self.window({"rerank": ranks | {"url": self.url + "/v2/reranks"}}) as window:
            self.assertEqual(window.rerank(ask, {})[1]["path"], "/v2/reranks")
            self.assertAlmostEqual(window.used["paid"], 0.18)  # 没说用了多少 token，按 9 个字算
            self.assertEqual((window.env()["OPENAI_RERANK_MODEL"], window.talk(CHAT, HELLO, {})[0]), ("ranker", 404))

    # ---------- 外部工具 ----------

    def test_tools_are_recorded_and_replayed(self):
        """搜索结果每次都不一样。录下来以后，每一版看到的都是同一份。"""
        tools, answers = {"search": {"url": self.url + "/find", "key": "VECTOR_KEY", "price": 2, "calls": 3}}, []
        purse = Purse(self.store, "甲")
        for _ in range(2):
            with self.window({}, purse=purse, tools=tools) as window:
                base = window.env()["OPENAI_BASE_URL"].removesuffix("/v1") + "/tools/search"
                answers.append([self.post(window, None, "/web?q=1", method="GET", base=base), self.post(window, {"q": 1, "key": window.token}, "/web", base=base)])
                self.assertEqual(self.post(window, None, "/web", method="DELETE", base=base)[0], 405)
                self.assertEqual((self.post(window, None, "", method="GET", base=base)[0], self.post(window, None, "", method="GET", base=base)[0]), (200, 429))
                self.assertEqual(self.post(window, None, "", method="GET", base=base.replace("search", "没写的".encode().hex()))[0], 404)
                worth = window.used["tools"]
        self.assertEqual(answers[0], answers[1])
        self.assertEqual((len(self.upstream.asked), purse.spent, worth), (3, 6, 6))  # 两版一共只真的问了 3 次
        self.assertEqual(self.upstream.asked[1]["body"], {"q": 1, "key": "real-key-2"})  # 密钥写在哪都行，出门前换成真的
        self.assertNotIn("real-key-2", json.dumps([self.store._one("SELECT GROUP_CONCAT(id) FROM answers")[0]]))

    def test_a_tool_that_rejects_the_key_is_not_blamed_on_the_code(self):
        self.upstream.status = 401
        with self.window({}, tools={"search": {"url": self.url, "key": "VECTOR_KEY"}}) as window:
            window.use("GET", "/tools/search/a", b"", {})
        self.assertIn("工具 search 不接受请求：HTTP 401", window.trouble)

    # ---------- 计划写错了 ----------

    def test_mistakes_about_models_are_explained(self):
        for embedding, budget, why in (
                ({"name": "bge"}, None, "默认的 DeepSeek 没有向量接口"), ({"url": "http://x"}, None, "要有 name"),
                ({"name": "bge", "url": "http://x", "size": 3}, None, "字段只能是"), ({"name": "bge", "url": "http://x", "price": -1}, None, "price 写得不对"),
                ({"name": "bge", "url": "http://x"}, 5, "embedding 里就要写 price")):
            with self.subTest(why), self.assertRaisesRegex(AuditError, why):
                check_model({"embedding": embedding} | ({"budget": budget} if budget else {}))
        for model, why in (({"name": "deepseek-flash", "rerank": {"name": "ranker"}}, "默认的 DeepSeek 没有重排接口"), ({"name": "a", "api": "soap"}, "api 只能是 chat、responses、messages"),
                           ({"calls": 3}, "要有 name"), ({"name": "a", "calls": 0}, "calls 写得不对"), ({"name": "a", "budget": 3}, "还要写明 prices")):
            with self.subTest(why), self.assertRaisesRegex(AuditError, why):
                check_model(model)
        for model in ({}, {"name": "a"}, {"rerank": {"name": "ranker", "url": "http://x"}}, {"embedding": {"name": "bge", "url": "http://x", "price": 0}, "budget": 1}):
            check_model(model)
        with self.assertRaisesRegex(AuditError, "model 里要写 calls"):
            self.model.pop("calls")
            self.begin("甲")
            self.once()

    def test_mistakes_about_tools_are_explained(self):
        for tools, model, why in (({"搜索": {"url": "http://x"}}, {}, "工具的名字只能用"), ({"a": {"url": "x.com"}}, {}, "以 http:// 或 https:// 开头"),
                                  ({"a": {"url": "http://x", "how": 1}}, {}, "字段只能是"), ({"a": {"url": "http://x"}}, {"budget": 1}, "就要写 price")):
            with self.subTest(why), self.assertRaisesRegex(AuditError, why):
                check_tools(tools, model)
        check_tools({"a": {"url": "http://x/v1", "key": "K", "calls": 3, "price": 0}}, {"budget": 1})


if __name__ == "__main__":
    unittest.main()
