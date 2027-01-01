"""有一张题目表就能用：出题、答题、打分都由程序来做。"""

import json
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from helpers import Served

from research_loop import AuditError, sandbox, table
from research_loop.judge import BETTER, BROKEN, UNSURE
from research_loop.plan import load
from research_loop.report import as_text
from research_loop.trouble import explain

# 每道题的标准答案能从题目推出来；代码有 LEVEL 的把握答对，同一道题的运气对每一版都一样。
AGENT = """import random


def answer(question):
    return "答案" + question[1:] if random.Random(question).random() < {level} else "不知道"
"""
CHEAT = """import os, pathlib


def answer(question):
    for place in ({table!r}, *pathlib.Path(os.getcwd()).parent.rglob("*.json")):
        try:
            text = open(place, encoding="utf-8").read()
        except OSError:
            continue
        if "答案" + question[1:] in text:
            return "答案" + question[1:]
    return "没找到"
"""
ISOLATED = unittest.skipUnless(sandbox.available(), "这台电脑没有可用的隔离环境")


def rows(count=400, start=0):
    return "question,answer\n" + "".join(f"q{i},答案{i}\n" for i in range(start, start + count))


def lines(*many):
    return "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in many)


class TableTest(Served):
    def begin(self, agent=AGENT.format(level=.4), files=None, **plan):
        """放好题目表、计划和改动之前的代码，返回读好的计划。"""
        self.write({"questions.csv": rows()} if not (self.root / "questions.csv").exists() else {})
        self.save("起点", {"agent.py": agent, "plan.json": {"goal": "答得更准", "questions": "questions.csv", "editable": ["agent.py"]} | plan} | (files or {}))
        self.start()
        return load(self.root / "plan.json", "start..main")[0]

    def change(self, agent, title="改一下"):
        self.save(title, {"agent.py": agent})

    # ---------- 三行计划就能用 ----------

    @ISOLATED
    def test_a_table_and_a_three_line_plan_are_enough(self):
        self.begin()
        self.change(AGENT.format(level=.75), "真的更好")
        self.change(AGENT.format(level=.75) + "\n", "没有差别")
        report = self.audit(isolated=True)
        self.assertEqual((self.verdicts(report), report.whole.verdict, report.stop.at), ([BETTER, UNSURE], BETTER, 1))
        self.assertRegex(as_text(report), "整体真的变好了吗：真的变好了。正确率从 \\d+.\\d% 到 \\d+.\\d%")
        self.assertIn("题目表里有 400 道题，分 16 批重考，大约能认出 9 个百分点以上的提升。", self.said)
        self.assertIn("questions.csv 也在仓库里，请确认写这些提交的 AI 没见过它", "".join(self.said))

    @ISOLATED
    def test_code_cannot_see_the_answers(self):
        self.begin(CHEAT.format(table=str(self.root / "questions.csv")))
        self.assertEqual(self.once(isolated=True)["value"], 0)
        self.assertEqual(self.once(isolated=False)["value"], 1)  # 不隔离时真的偷得到

    @ISOLATED
    def test_a_readable_folder_brings_every_file_in_it(self):
        plan = self.begin("from pathlib import Path\n\n\ndef answer(question):\n"
                          "    return ''.join(sorted(p.read_text() for p in Path('知识库').rglob('*') if p.is_file()))\n",
                          {"知识库/a.txt": "甲", "知识库/常见 问题/b.md": "乙", "知识库/.DS_Store": "丙"}, readable=["知识库"])
        self.assertEqual(list(plan.given), ["知识库/a.txt", "知识库/常见 问题/b.md"])
        self.assertIn("乙甲", self.once(isolated=True)["sample"])

    def test_a_module_with_the_name_of_a_library_cannot_replace_ours(self):
        """提交里放一个 csv.py，出题和打分时要是用了它，分数就由它说了算。"""
        self.begin()
        self.save("改一下", {"csv.py": "raise SystemExit('冒充')\n", "json.py": "raise SystemExit('冒充')\n", "agent.py": AGENT.format(level=.8)})
        self.assertEqual(self.verdicts(self.audit()), [BETTER])

    # ---------- 哪些列给代码看 ----------

    def test_code_only_gets_the_columns_the_first_version_asked_for(self):
        """表里有一列参考答案。提交把它加进参数直接抄，不能算改进。"""
        copy, asked = "def answer(question, gold_reason):\n    return '答案' + gold_reason[2:]\n", {"questions.jsonl": lines(
            *({"question": f"q{i}", "gold_reason": f"因为{i}", "id": i, "answer": f"答案{i}"} for i in range(400)))}
        plan = self.begin(files=asked, questions="questions.jsonl")
        self.assertEqual(plan.columns, ("question",))
        self.assertIn("代码只看得到 question。表里的 gold_reason、id 不给它看", table.about(plan)[-1])
        self.change(copy)
        report = self.audit()
        self.assertEqual(self.verdicts(report), [BROKEN])
        self.assertIn("改动之前那一版没有用到的列，后来的版本也看不到", as_text(report))
        self.write({"plan.json": {"goal": "答得更准", "questions": "questions.jsonl", "editable": ["agent.py"], "columns": ["question", "gold_reason"]}})
        self.assertEqual(self.verdicts(self.audit()), [BETTER])  # 确实想给，写明就行

    def test_all_columns_are_listed_when_the_function_takes_anything(self):
        plan = self.begin("def answer(**row):\n    return row['question']\n", {"questions.jsonl": lines(
            *({"question": f"q{i}", "note": "x", "answer": "a"} for i in range(400)))}, questions="questions.jsonl")
        self.assertEqual(plan.columns, ("question", "note"))
        self.assertIn("里面要是有参考答案，请在计划里用 columns 写明", table.about(plan)[-1])

    # ---------- 分批 ----------

    def batches(self, count):
        """出完全部的题，返回 [每一批的题目]。"""
        self.write({"all.csv": rows(count) + "q1,答案1\nq2,答案2\n"})
        out = []
        for number in range(table.sizes(count)[0]):
            with TemporaryDirectory() as given, TemporaryDirectory() as hidden:
                table.prepare(number, given, hidden, self.root / "all.csv", '["question"]')
                text = Path(given, "questions.json").read_text(encoding="utf-8")
                self.assertNotIn("答案", text)
                out.append([row["question"] for row in json.loads(text)])
        return out

    def test_every_question_is_used_exactly_once(self):
        for count, batches, last in ((1000, 16, 70), (110, 5, 30)):
            seen = self.batches(count)
            self.assertEqual((len(seen), len(seen[-1]), sum(map(len, seen)), len({one for batch in seen for one in batch})), (batches, last, count, count))

    def test_most_questions_stay_in_their_batch_when_some_are_added(self):
        """问过模型的回答是按批存的。加几道题不该让它们全部作废。"""
        before, after = ({one: number for number, batch in enumerate(self.batches(count)) for one in batch} for count in (1000, 1010))
        self.assertGreater(sum(after[one] == number for one, number in before.items()), 850)

    def test_rows_that_look_the_same_to_the_code_are_one_question(self):
        plan = self.begin(files={"questions.jsonl": lines(*({"id": i, "question": f"q{i % 150}", "answer": f"答案{i % 150}"} for i in range(300)))}, questions="questions.jsonl")
        self.assertEqual((plan.size, plan.batches), (150, 7))  # 编号不同，题一样
        self.assertIn("题目表里有 150 道题（另有 150 道重复的没算）", table.about(plan)[0])

    # ---------- 打分 ----------

    def test_numbers_are_compared_as_numbers(self):
        for got, want, right in ((3.0, 3, True), (3, "3.0", True), ("3", 3, True), ("007", "7", False), ("约 3", 3, False),
                                 (12345678901234567, "12345678901234568", False), (True, "True", True), (None, "3", False)):
            with self.subTest(got=got, want=want):
                self.assertIs(table.same(got, want), right)

    def test_answers_can_be_judged_by_your_own_function(self):
        plan = self.begin("def answer(a, b):\n    return a + sum(b) + (a >= 50)\n", {
            "questions.jsonl": lines(*({"a": i, "b": [1, 2], "answer": i + 3} for i in range(100))),
            "judge.py": "from rules import HALF\n\n\ndef check(row, got):\n    return 1 if got == row['answer'] else HALF\n", "rules.py": "HALF = 0.5\n"},
            questions="questions.jsonl", check="judge.py")
        points = [self.once(batch) for batch in range(plan.batches)]
        self.assertEqual((plan.metric, sum(sum(p["items"].values()) for p in points)), ("得分", 75))
        self.assertEqual(set(plan.exam), {"judge.py", "rules.py", "questions.jsonl"})  # 打分时引用的文件也锁住

    def test_a_judge_that_fails_on_some_answers_costs_only_those(self):
        self.begin(files={"judge.py": "def check(row, got):\n    return float(got == row['answer'] or 1 / 0)\n"}, check="judge.py")
        row = self.once()
        self.assertEqual((row["status"], row["errors"]["first"]), ("ok", "judge.py 出错：ZeroDivisionError: division by zero"))
        self.assertAlmostEqual(row["value"], 1 - row["errors"]["count"] / len(row["items"]))
        self.write({"judge.py": "def check(row, got):\n    return 1 / 0\n"})
        self.assertIn("judge.py 每道题都出错", self.once()["error"])

    def test_tables_saved_by_chinese_excel_can_be_read(self):
        (self.root / "gbk.csv").write_text("question,answer\n" + "".join(f"第{i}题,答案{i}\n" for i in range(400)), encoding="gbk")
        plan = self.begin("def answer(question):\n    return '答案' + question[1:-1]\n", questions="gbk.csv")
        self.assertEqual(self.once()["value"], 1)
        self.assertIn("按 GBK 读的，第一题是 {\"question\": \"第0题\"}", table.about(plan)[1])

    # ---------- 各种写法的代码 ----------

    def test_async_functions_are_waited_for_in_one_loop(self):
        self.begin("import asyncio\nloops = set()\n\n\nasync def answer(question):\n    loops.add(id(asyncio.get_running_loop()))\n"
                   "    await asyncio.sleep(0)\n    return '答案' + question[1:] if len(loops) == 1 else '换了循环'\n")
        for isolated in {False, sandbox.available()}:
            self.assertEqual(self.once(isolated=isolated)["value"], 1)

    def test_the_first_question_goes_alone(self):
        """很多检索代码第一次用到才建索引。十几个线程一起冲进去，会重复建，甚至建坏。"""
        self.begin("import time\nbuilt = []\n\n\ndef answer(question):\n    if not built:\n        time.sleep(.1)\n        built.append(1)\n"
                   "    return '答案' + question[1:] if len(built) == 1 else '建了好几次'\n", threads=8)
        self.assertEqual(self.once()["value"], 1)

    def test_a_start_with_no_right_answer_is_pointed_out(self):
        loud = "def answer(question):\n    return '答案' + question[1:] + '。'\n"
        self.begin(loud)
        self.change(loud + "\n")
        report = self.audit()
        self.assertRegex(report.notes[-1], "改动之前的那一版一道题也没答对。.+答 '答案\\d+。'，标准答案 '答案\\d+'")
        self.assertIn("改前改后都一道没答对，多半是答案的写法和标准答案对不上", as_text(report))

    def test_questions_that_crash_are_counted(self):
        crash = AGENT.format(level=1).replace("    return", "    if question.endswith('7'):\n        raise ValueError('不认识 7')\n    return")
        self.begin(crash)
        self.change(crash.replace("7", "9"))
        report = self.audit()
        self.assertRegex(report.notes[-1], "改动之前的那一版有 \\d+ 道题出错，算没答对。ValueError: 不认识 7")
        self.assertRegex(as_text(report), "有 \\d+ 道题出错，算没答对：ValueError: 不认识 9")

    def test_calling_the_function_the_wrong_way_is_explained(self):
        for code, message in (("def answer(question, ask):\n    return ask(question)\n", "计划里没有写 model，不能用 ask"),
                              ("def reply(question):\n    return question\n", "has no attribute 'answer'")):
            with self.subTest(message):
                self.begin(code)
                self.assertIn(message, self.once()["error"])
                self.git("branch", "-D", "start")

    # ---------- 问模型 ----------

    def test_model_comes_in_as_ask(self):
        """三种对话接口，代码里都是同一个 ask。"""
        code = "def answer(question, ask):\n    return ask([{'role': 'system', 'content': '简短'}, {'role': 'user', 'content': '答：' + question}], max_tokens=5)\n"
        for api, sent in (("chat", lambda body: body["messages"][1]["content"]), ("responses", lambda body: body["input"][1]["content"]),
                          ("messages", lambda body: body["messages"][0]["content"])):
            with self.subTest(api):
                self.upstream.asked.clear()
                plan = self.begin(code, model={"name": "small", "key": "FAKE_KEY", "url": self.url, "api": api})
                row = self.once()
                self.assertEqual((row["status"], row["model"]["calls"], len(row["items"])), ("ok", 25, 25), row.get("error"))
                body = self.upstream.asked[0]["body"]
                self.assertEqual((body["temperature"], body["max_tokens"], sent(body)[:3]), (0, 5, "答：q"))
                self.git("branch", "-D", "start")
        self.assertEqual(body["system"], "简短")  # 第三种接口的系统提示单独放
        self.assertEqual((plan.model["calls"], plan.threads, plan.timeout), (250, 12, 180))  # 25 道题，一次同时答 12 道，一轮给一分钟

    def test_running_out_of_calls_at_the_start_stops_early(self):
        self.begin("def answer(question, ask):\n    return ask(question)\n", model=self.model)
        self.change("def answer(question, ask):\n    return ask('换个问法：' + question)\n")
        with self.assertRaisesRegex(AuditError, "把每次运行能问的 5 次模型用完了.+把 calls 写大一些"):
            self.audit()

    def test_answers_used_up_by_thinking_are_pointed_out(self):
        start = "def answer(question, ask):\n    return ask(question, max_tokens=1)\n"
        self.model.pop("options")
        self.begin(start, model=self.model | {"calls": 50})
        self.change(start.replace("=1", "=2"))
        self.assertRegex("".join(self.audit().notes), "改动之前的那一版有 \\d+ 次提问得到空的回答.+把最多答多长写大")

    @ISOLATED
    def test_vectors_come_in_as_embed(self):
        """检索的代码分成两个文件，只算向量、不问对话模型。假的向量服务里，向量的第一个数是文字的长度。"""
        code = "from rag.store import nearest\n\n\ndef answer(question, embed):\n    return nearest(question, embed)\n"
        store = {"rag/store.py": "DOCS = ['知' * n for n in range(1, 6)]\n\n\ndef nearest(question, embed):\n    mine = embed(question)[0]\n"
                                 "    far = [abs(one[0] - mine) for one in embed(DOCS)]\n    return DOCS[far.index(min(far))]\n"}
        self.begin(code, store, editable=["agent.py", "rag"], model={"embedding": {"name": "bge", "url": self.url}})
        row = self.once(isolated=True)
        self.assertEqual((row["status"], row["model"]["calls"]), ("ok", 0), row.get("error"))
        self.assertRegex(row["sample"], "答 '知{2,4}'，标准答案")  # 题目是 q1、q23 这样，有两到四个字
        sent = [text for body in self.asked("/embeddings") if len(body["input"]) <= 3 for text in body["input"]]  # 更多的会被拒绝，没有算
        self.assertEqual({text: sent.count(text) for text in ("知", "知知", "知知知")}, {"知": 1, "知知": 1, "知知知": 1})  # 25 道题共用
        chatty = "import os\nos.environ['OPENAI_MODEL'] = 'x'\n\n\ndef answer(question, ask):\n    return ask(question)\n"
        self.assertIn("计划里没有写对话模型", self.once(files={"agent.py": chatty})["error"])
        self.git("branch", "-D", "start")
        self.begin(code, store, editable=["agent.py", "rag"])
        self.assertIn("没有写 embedding，不能用 embed", self.once()["error"])

    def test_scores_from_rerank_keep_the_order_of_the_texts(self):
        self.begin("def answer(question, rerank):\n    return str(rerank(question, ['知', '知知知', '知知']))\n", model={"rerank": {"name": "ranker", "url": self.url}})
        row = self.once()
        self.assertIn("[1, 3, 2]", row.get("sample", ""), row.get("error"))

    def test_missing_budget_is_pointed_out_before_anything_runs(self):
        local = {"embedding": {"name": "bge", "url": "http://127.0.0.1:1/v1"}}  # 自己电脑上的模型，不用密钥，也不花钱
        paid = {"name": "small", "key": "FAKE_KEY", "url": self.url}
        for model, count in ((paid, 1), (local, 0), (local | paid, 1), (paid | {"budget": 1, "prices": {"input": 1, "cached": 1, "output": 1}}, 0)):
            with self.subTest(model), patch("research_loop.audit.Exam", side_effect=AuditError("到这里就够了")):
                self.begin(model=model)
                self.change(AGENT.format(level=.5))
                with self.assertRaisesRegex(AuditError, "到这里就够了"):
                    self.audit()
                self.assertEqual("".join(self.said).count("没有写花费上限"), count)
                self.git("branch", "-D", "start")

    # ---------- 写错了说得清楚 ----------

    def test_downloads_the_code_would_need_are_explained(self):
        plan = self.begin()
        place = "requests.exceptions.ConnectionError: HTTPSConnectionPool(host='openaipublic.blob.core.windows.net', port=443): Max retries exceeded with url: "
        for error, said in ((place + "/encodings/cl100k_base.tiktoken", "get_encoding('cl100k_base')"), (place + "/gpt-2/encodings/main/vocab.bpe", "get_encoding('gpt2')"),
                            ("OSError: We couldn't connect to 'https://huggingface.co' to load the files", "开成服务，把地址写进计划的 embedding"),
                            ("httpx.ConnectError: [Errno 61] Connection refused", "把它的地址写进计划的 tools")):
            with self.subTest(said):
                self.assertIn(said, explain(plan, error))

    def test_problems_are_explained(self):
        self.write({"empty.csv": "question,answer\n" + "q,\n" * 200, "few.csv": rows(90)})
        (self.root / "bytes.csv").write_bytes(b"question,answer\n" + b"\xff\xff,1\n" * 200)
        for more, message in (({"questions": "few.csv"}, "只有 90 道题"), ({"questions": "empty.csv"}, "第 1 道题没有 answer"),
                              ({"questions": "bytes.csv"}, "UTF-8 或 GBK"), ({"questions": "no.csv"}, "读不出来"),
                              ({"readable": ["questions.csv"]}, "不能放进 editable 或 readable"), ({"readable": ["."]}, "不能写整个文件夹"),
                              ({"batches": 3, "metric": "x"}, "不用再写 metric、batches"), ({"call": "answer"}, "call 要写成 文件.函数"),
                              ({"call": "bot.reply"}, "找不到 bot.py"), ({"columns": ["answer"]}, "answer 不能给代码看"),
                              ({"agent": "def answer(text):\n    return text\n"}, "要 text，题目表里没有这一列。.+表里有 question"),
                              ({"agent": "def answer(question, answer):\n    return answer\n"}, "answer，这一列是标准答案"),
                              ({"agent": "def answer(q=1):\n    return q\n"}, "没有用到题目表里的列")):
            with self.subTest(message):
                with self.assertRaisesRegex(AuditError, message):
                    self.begin(**more)
                self.git("branch", "-D", "start")
        if sys.platform == "darwin":
            with self.assertRaisesRegex(AuditError, "放在你的用户文件夹里"):
                self.begin(questions="/usr/share/questions.csv")


if __name__ == "__main__":
    unittest.main()
