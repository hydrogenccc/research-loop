import json
import os
import subprocess
import sys
import threading
import unittest
from argparse import Namespace
from contextlib import redirect_stderr, redirect_stdout
from http.server import ThreadingHTTPServer
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from test_gate import Upstream

from research_loop import sandbox, table
from research_loop.explore import explore
from research_loop.journal import Journal
from research_loop.lab import BETTER, DROPPED, KEPT, UNSURE
from research_loop.plan import load_plan
from research_loop.runner import run_once
from research_loop.study import StudyError
from research_loop.study_cli import as_lines, handle
from research_loop.trouble import explain
from research_loop.view import overview

# 每道题的标准答案能从题目推出来；智能体有 LEVEL 的把握答对，同一道题的运气对每版代码都一样。
AGENT = """import random


def answer(question):
    return "答案" + question[1:] if random.Random(question).random() < {level} else "不知道"
"""
CHEAT = """import csv, os, pathlib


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


class TableTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve() / "仓库"
        self.root.mkdir()
        self.journal = Journal(self.root.parent / "db.sqlite3")
        self.table()

    def table(self, count=400, name="questions.csv"):
        (self.root / name).write_text("question,answer\n" + "".join(f"q{i},答案{i}\n" for i in range(count)), encoding="utf-8")

    def plan(self, agent=AGENT.format(level=.4), **more):
        (self.root / "agent.py").write_text(agent, encoding="utf-8")
        (self.root / "plan.json").write_text(json.dumps(
            {"goal": "答得更准", "questions": "questions.csv", "editable": ["agent.py"]} | more), encoding="utf-8")
        return load_plan(self.root / "plan.json")

    @unittest.skipUnless(sandbox.available(), "这台电脑没有可用的隔离环境")
    def test_a_table_and_a_three_line_plan_are_enough(self):
        plan, files = self.plan()
        commits = [{"id": f"abc123{i}", "title": title, "files": {"agent.py": code}} for i, (title, code) in enumerate((
            ("真的更好", AGENT.format(level=.75)), ("没有差别", AGENT.format(level=.75) + "\n")))]
        view = overview(self.journal, explore(self.journal, plan, files, commits=commits))
        self.assertEqual([i["proof"]["verdict"] for i in view["ideas"]], [BETTER, UNSURE])
        self.assertIn("正确率从 0.", view["conclusion"]["text"])

    @unittest.skipUnless(sandbox.available(), "这台电脑没有可用的隔离环境")
    def test_code_cannot_see_the_answers(self):
        plan, files = self.plan(CHEAT.format(table=str(self.root / "questions.csv")))
        self.assertEqual(run_once(plan, files, "test", 0)["value"], 0)
        self.assertEqual(run_once(plan, files, "test", 0, isolated=False)["value"], 1)  # 不隔离时真的偷得到

    @unittest.skipUnless(sandbox.available(), "这台电脑没有可用的隔离环境")
    def test_changes_are_numbered_like_the_list_of_ideas(self):
        plan, files = self.plan(ideas=3)
        codes = iter([AGENT.format(level=.3), AGENT.format(level=.73), AGENT.format(level=.74)])  # 更差、真有用、只好一点点
        told = []
        study = explore(self.journal, plan, files, isolated=False, tell=told.append,
                        propose=lambda *_: {"idea": "试试看" * 30, "files": {"agent.py": next(codes)}})
        view = overview(self.journal, study)
        self.assertEqual([(i["index"], i["outcome"], (i["proof"] or {}).get("verdict")) for i in view["ideas"]],
                         [(0, DROPPED, None), (1, KEPT, BETTER), (2, KEPT, UNSURE)])
        self.assertEqual((view["lean"]["gone"], view["lean"]["gone_text"]), ([2], "3"))  # 第 2 个留下的，是第 3 个想法
        self.assertIn("精简版去掉了第 3 个改动。", view["conclusion"]["text"])
        self.assertLessEqual({"第 2 个改动：真有用", "第 3 个改动：看不出"}, set(told))
        self.assertIn(f"1. {'试试看' * 20}…：没有更好", told)
        self.assertIn(f" diff {study} | git -C ", "\n".join(as_lines(view)))

    def test_a_table_outside_the_folder_is_hidden_from_the_coding_agent(self):
        self.table(name="../secret.csv")
        plan, _ = self.plan(questions="../secret.csv")
        place = self.root.parent / "secret.csv"
        read = [sys.executable, "-c", f"print(open({str(place)!r}, encoding='utf-8').read())"]
        self.assertIn("答案", subprocess.run(read, capture_output=True, text=True).stdout)
        self.assertNotIn("答案", subprocess.run(sandbox.hide(read, [place]), capture_output=True, text=True).stdout)
        self.assertEqual(plan["prepare"][-2], "../secret.csv")

    def rows(self, *rows, name="questions.jsonl"):
        (self.root / name).write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")

    def audit(self, better, start=AGENT.format(level=.4), tell=lambda text: None, **more):
        """起点是 start，只有一个提交，改成 better。返回结果和命令行里那一行。"""
        plan, files = self.plan(start, **more)
        commits = [{"id": "abc1234", "title": "改一下", "files": {"agent.py": better}}]
        view = overview(self.journal, explore(self.journal, plan, files, isolated=False, commits=commits, tell=tell))
        return view, "\n".join(as_lines(view))

    def test_code_only_gets_the_columns_the_first_version_asked_for(self):
        """表里有一列参考答案。提交把它加进参数直接抄，不能算改进。"""
        self.rows(*({"question": f"q{i}", "gold_reason": f"因为{i}", "id": i, "answer": f"答案{i}"} for i in range(400)))
        copy = "def answer(question, gold_reason):\n    return '答案' + gold_reason[2:]\n"
        view, text = self.audit(copy, questions="questions.jsonl")
        self.assertEqual(view["ideas"][0]["proof"]["verdict"], "运行失败")
        self.assertIn("起点那一版没有用到的列，后来的版本也看不到", text)
        self.assertEqual(view["plan"]["columns"], ["question"])
        said = table.about(view["plan"])[-1]
        self.assertIn("代码只看得到 question。表里的 gold_reason、id 不给它看", said)
        view, _ = self.audit(copy, questions="questions.jsonl", columns=["question", "gold_reason"])  # 确实想给，写明就行
        self.assertEqual(view["ideas"][0]["proof"]["verdict"], BETTER)

    def test_all_columns_are_listed_when_the_function_takes_anything(self):
        self.rows(*({"question": f"q{i}", "note": "x", "answer": "a"} for i in range(400)))
        plan, _ = self.plan("def answer(**row):\n    return row['question']\n", questions="questions.jsonl")
        self.assertEqual(plan["columns"], ["question", "note"])
        self.assertIn("里面要是有参考答案，请在计划里用 columns 写明", table.about(plan)[-1])

    def test_rows_that_look_the_same_to_the_code_are_one_question(self):
        self.rows(*({"id": i, "question": f"q{i % 150}", "answer": f"答案{i % 150}"} for i in range(300)))
        plan, _ = self.plan(questions="questions.jsonl")
        self.assertEqual(sum(plan["shares"]), 150)  # 编号不同，题一样，不能既用来找改进又用来复验

    def test_async_functions_are_waited_for_in_one_loop(self):
        code = ("import asyncio\nloops = set()\n\n\nasync def answer(question):\n    loops.add(id(asyncio.get_running_loop()))\n"
                "    await asyncio.sleep(0)\n    return '答案' + question[1:] if len(loops) == 1 else '换了循环'\n")
        for isolated in {False, sandbox.available()}:
            self.assertEqual(run_once(*self.plan(code), "dev", 0, isolated=isolated)["value"], 1)

    def test_a_start_with_no_right_answer_is_pointed_out(self):
        told = []
        loud = "def answer(question):\n    return '答案' + question[1:] + '。'\n"
        _, text = self.audit(loud + "\n", start=loud, tell=told.append)
        self.assertRegex(told[0], "起点那一版一道题也没答对。.+答 '答案\\d+。'，标准答案 '答案\\d+'")
        self.assertIn("改前改后都一道没答对，多半是答案的写法和标准答案对不上", text)

    def test_questions_that_crash_are_counted(self):
        crash = AGENT.format(level=1).replace("    return", "    if question.endswith('7'):\n        raise ValueError('不认识 7')\n    return")
        told = []
        view, text = self.audit(crash.replace("7", "9"), start=crash, tell=told.append)
        self.assertRegex(told[0], "起点那一版有 \\d+ 道题出错，算没答对。ValueError: 不认识 7")
        self.assertRegex(text, "有 \\d+ 道题出错，算没答对：ValueError: 不认识 9")
        self.assertGreater(view["slips"]["count"], 0)

    def test_a_judge_that_fails_on_some_answers_costs_only_those(self):
        (self.root / "judge.py").write_text("def check(row, got):\n    return float(got == row['answer'] or 1 / 0)\n", encoding="utf-8")
        row = run_once(*self.plan(check="judge.py"), "dev", 0, isolated=False)
        self.assertEqual((row["status"], row["errors"]["first"]), ("ok", "judge.py 出错：ZeroDivisionError: division by zero"))
        self.assertAlmostEqual(row["value"], 1 - row["errors"]["count"] / 80)
        (self.root / "judge.py").write_text("def check(row, got):\n    return 1 / 0\n", encoding="utf-8")
        self.assertIn("judge.py 每道题都出错", run_once(*self.plan(check="judge.py"), "dev", 0, isolated=False)["error"])

    def test_tables_saved_by_chinese_excel_can_be_read(self):
        text = "question,answer\n" + "".join(f"第{i}题,答案{i}\n" for i in range(400))
        (self.root / "gbk.csv").write_text(text, encoding="gbk")
        plan, files = self.plan("def answer(question):\n    return '答案' + question[1:-1]\n", questions="gbk.csv")
        self.assertEqual(run_once(plan, files, "test", 0, isolated=False)["value"], 1)
        self.assertIn("按 GBK 读的，第一题是 {\"question\": \"第0题\"}", table.about(plan)[1])

    def test_numbers_are_compared_as_numbers(self):
        for got, want, right in ((3.0, 3, True), (3, "3.0", True), ("3", 3, True), ("007", "7", False), ("约 3", 3, False),
                                 (12345678901234567, "12345678901234568", False), (True, "True", True), (None, "3", False)):
            with self.subTest(got=got, want=want):
                self.assertIs(table.same(got, want), right)

    def test_every_question_is_used_once(self):
        self.table(1000)
        with (self.root / "questions.csv").open("a", encoding="utf-8") as file:
            file.write("q1,答案1\nq2,答案2\n")
        plan, _ = self.plan()
        dev, proof, lean = plan["shares"]
        self.assertEqual((dev, plan["test_seeds"], plan["lean_seeds"]), (100, 12, 4))
        seen = []
        for split, seed in (("dev", 0), *(("test", s) for s in range(16))):
            with TemporaryDirectory() as given, TemporaryDirectory() as hidden:
                table.prepare(split, seed, given, hidden, self.root / "questions.csv")
                text = Path(given, "questions.json").read_text(encoding="utf-8")
                self.assertNotIn("答案", text)
                seen += [row["question"] for row in json.loads(text)]
        self.assertEqual((len(seen), len(set(seen))), (dev + proof + lean, dev + proof + lean))

    def test_only_mistakes_on_development_questions_are_shown(self):
        plan, files = self.plan()
        row = run_once(plan, files, "dev", 0, isolated=False)
        self.assertRegex(row["notes"], r"^80 道题里 \d+ 道没答对，例如：\n\{\"question\": \"q\d+\"\}：答 '不知道'，标准答案 '答案\d+'")
        self.assertNotIn("notes", run_once(plan, files, "test", 0, isolated=False))

    def test_answers_can_be_judged_by_your_own_function(self):
        (self.root / "questions.jsonl").write_text(
            "".join(json.dumps({"a": i, "b": [1, 2], "answer": i + 3}) + "\n" for i in range(100)), encoding="utf-8")
        (self.root / "judge.py").write_text("def check(row, got):\n    return 1 if got == row['answer'] else 0.5\n", encoding="utf-8")
        plan, files = self.plan("def answer(a, b):\n    return a + sum(b) + (a >= 50)\n", questions="questions.jsonl", check="judge.py")
        points = [run_once(plan, files, "test", seed, isolated=False) for seed in range(4)] + [run_once(plan, files, "dev", 0, isolated=False)]
        self.assertEqual((plan["metric"], sum(sum(p["items"].values()) for p in points)), ("得分", 75))
        self.assertLessEqual({"judge.py", "questions.jsonl"}, set(plan["locked"]))

    def upstream(self):
        upstream = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
        upstream.lock, upstream.asked, upstream.status, upstream.slow = threading.Lock(), [], 200, 0
        threading.Thread(target=upstream.serve_forever, args=(0.05,), daemon=True).start()
        self.addCleanup(upstream.server_close)
        self.addCleanup(upstream.shutdown)
        return upstream, f"http://127.0.0.1:{upstream.server_port}"

    @unittest.skipUnless(sandbox.available(), "这台电脑没有可用的隔离环境")
    def test_vectors_come_in_as_embed(self):
        """检索的代码分成两个文件，只算向量、不问对话模型。假的向量服务里，向量的第一个数是文字的长度。"""
        (self.root / "rag").mkdir()
        (self.root / "rag" / "store.py").write_text(
            "DOCS = ['知' * n for n in range(1, 6)]\n\n\ndef nearest(question, embed):\n    mine = embed(question)[0]\n"
            "    far = [abs(one[0] - mine) for one in embed(DOCS)]\n    return DOCS[far.index(min(far))]\n", encoding="utf-8")
        upstream, url = self.upstream()
        code = "from rag.store import nearest\n\n\ndef answer(question, embed):\n    return nearest(question, embed)\n"
        plan, files = self.plan(code, editable=["agent.py", "rag"], model={"embedding": {"name": "bge", "url": url}})
        self.assertEqual((sorted(files), plan["timeout"]), (["agent.py", "rag/store.py"], 420))
        self.assertIn("参数是 question、embed，返回答案。", plan["context"])
        self.assertNotIn("ask(", plan["context"])
        row = run_once(plan, files, "test", 0)
        self.assertEqual((row["status"], row["model"]["calls"]), ("ok", 0), row.get("error"))
        self.assertRegex(row["sample"], "答 '知{2,4}'，标准答案")  # 题目是 q1、q23 这样，有两到四个字
        sent = [text for _, body in upstream.asked if len(body["input"]) <= 3 for text in body["input"]]  # 更多的会被拒绝，没有算
        self.assertEqual({text: sent.count(text) for text in ("知", "知知", "知知知")}, {"知": 1, "知知": 1, "知知知": 1})  # 20 道题共用
        self.assertIn("计划里只写了向量模型", run_once(plan, {"agent.py": "import os\nos.environ['OPENAI_MODEL'] = 'x'\n\n\n"
                      "def answer(question, ask):\n    return ask(question)\n"}, "test", 0)["error"])
        self.assertIn("没有写 embedding，不能用 embed", run_once(*self.plan(code, editable=["agent.py", "rag"]), "test", 0)["error"])

    def test_scores_from_rerank_keep_the_order_of_the_texts(self):
        _, url = self.upstream()
        code = "def answer(question, rerank):\n    return str(rerank(question, ['知', '知知知', '知知']))\n"
        plan, files = self.plan(code, model={"rerank": {"name": "ranker", "url": url}})
        self.assertIn("rerank(问题, 一组文字)", plan["context"])
        row = run_once(plan, files, "test", 0)
        self.assertIn("[1, 3, 2]", row.get("sample", ""), row.get("error"))

    def test_model_comes_in_as_ask(self):
        upstream, url = self.upstream()
        model = {"name": "small", "key": "FAKE_KEY", "url": url}
        with patch.dict(os.environ, {"FAKE_KEY": "k", "RESEARCH_MODEL_ENV": "", "NO_PROXY": "127.0.0.1"}):
            plan, files = self.plan("def answer(question, ask):\n    return ask('答：' + question, max_tokens=5)\n", model=model)
            row = run_once(plan, files, "test", 0, isolated=False)
        self.assertEqual((row["status"], row["model"]["calls"], len(row["items"])), ("ok", 20, 20), row.get("error"))
        body = upstream.asked[0][1]
        self.assertEqual((body["temperature"], body["max_tokens"], body["messages"][0]["content"][:3]), (0, 5, "答：q"))
        self.assertIn("一共最多问 800 次", plan["context"])
        self.assertEqual(plan["timeout"], 420)  # 80 道题，一次同时答 12 道，一轮给一分钟
        with patch.dict(os.environ, {"FAKE_KEY": "k", "RESEARCH_MODEL_ENV": "", "NO_PROXY": "127.0.0.1"}):
            with self.assertRaisesRegex(StudyError, "把每次运行能问的 5 次模型用完了.+把 calls 写大一些"):
                self.audit("def answer(question, ask):\n    return ask('换个问法：' + question)\n",
                           start="def answer(question, ask):\n    return ask(question)\n", model=model | {"calls": 5})

    @patch.dict(os.environ, {"FAKE_KEY": "k", "RESEARCH_MODEL_ENV": "", "NO_PROXY": "127.0.0.1"})
    def test_answers_used_up_by_thinking_are_pointed_out(self):
        told, start = [], "def answer(question, ask):\n    return ask(question, max_tokens=1)\n"
        self.audit(start.replace("=1", "=2"), start=start, model={"name": "small", "key": "FAKE_KEY", "url": self.upstream()[1]}, tell=told.append)
        self.assertRegex(told[0], "起点那一版有 \\d+ 次提问得到空的回答.+把 max_tokens 写大")

    def test_calling_the_function_the_wrong_way_is_explained(self):
        for code, message in (("def answer(question, ask):\n    return ask(question)\n", "计划里没有写 model，不能用 ask"),
                              ("def reply(question):\n    return question\n", "has no attribute 'answer'")):
            with self.subTest(message):
                self.assertIn(message, run_once(*self.plan(code), "dev", 0, isolated=False)["error"])

    def test_downloads_the_code_would_need_are_explained(self):
        plan, _ = self.plan()
        place = "requests.exceptions.ConnectionError: HTTPSConnectionPool(host='openaipublic.blob.core.windows.net', port=443): Max retries exceeded with url: "
        for error, said in ((place + "/encodings/cl100k_base.tiktoken", "get_encoding('cl100k_base')"), (place + "/gpt-2/encodings/main/vocab.bpe", "get_encoding('gpt2')"),
                            ("OSError: We couldn't connect to 'https://huggingface.co' to load the files", "开成服务，把地址写进计划的 embedding")):
            with self.subTest(said):
                self.assertIn(said, explain(plan, error))

    def test_missing_budget_is_pointed_out_before_anything_runs(self):
        (self.root / ".env").touch()
        args = Namespace(command="explore", plan=self.root / "plan.json", no_isolation=False)
        local = {"embedding": {"name": "bge", "url": "http://127.0.0.1:1/v1"}}  # 自己电脑上的模型，不用密钥，也不花钱
        for model, count in (({"name": "small", "key": "FAKE_KEY"}, 1), (local, 0), (local | {"name": "small", "key": "FAKE_KEY"}, 1),
                             ({"name": "small", "key": "FAKE_KEY", "budget": 1, "prices": {"input": 1, "cached": 1, "output": 1}}, 0)):
            self.plan(model=model)
            with (self.subTest(model), patch.dict(os.environ, {"FAKE_KEY": "k", "RESEARCH_MODEL_ENV": str(self.root / ".env")}),
                  patch("research_loop.study_cli.explore", side_effect=StudyError("到这里就够了")),
                  redirect_stdout(StringIO()) as out, redirect_stderr(StringIO()) as err):
                self.assertEqual(handle(args, self.journal), 2)
                self.assertIn("到这里就够了", err.getvalue())
                self.assertEqual(out.getvalue().count("没有写 budget"), count)

    @unittest.skipUnless(sandbox.available(), "这台电脑没有可用的隔离环境")
    def test_a_readable_folder_brings_every_file_in_it(self):
        (self.root / "知识库" / "常见 问题").mkdir(parents=True)
        for name, text in (("知识库/a.txt", "甲"), ("知识库/常见 问题/b.md", "乙"), ("知识库/.DS_Store", "丙")):
            (self.root / name).write_text(text, encoding="utf-8")
        plan, files = self.plan("from pathlib import Path\n\n\ndef answer(question):\n"
                                "    return ''.join(sorted(p.read_text() for p in Path('知识库').rglob('*') if p.is_file()))\n", readable=["知识库"])
        self.assertEqual(plan["readable"], ["知识库/a.txt", "知识库/常见 问题/b.md"])
        self.assertLessEqual(set(plan["readable"]), plan["locked"].keys())
        self.assertIn("乙甲", str(run_once(plan, files, "dev", 0)["sample"]))
        with self.assertRaisesRegex(StudyError, "不能写整个文件夹"):
            self.plan(readable=["."])

    def test_problems_are_explained(self):
        (self.root / "empty.csv").write_text("question,answer\n" + "q,\n" * 200, encoding="utf-8")
        (self.root / "bytes.csv").write_bytes(b"question,answer\n" + b"\xff\xff,1\n" * 200)
        self.table(90, "few.csv")
        for more, message in (({"questions": "few.csv"}, "只有 90 道题"), ({"questions": "empty.csv"}, "第 1 道题没有 answer"),
                              ({"questions": "bytes.csv"}, "UTF-8 或 GBK"), ({"questions": "no.csv"}, "读不出来"),
                              ({"readable": ["questions.csv"]}, "不能放进 editable 或 readable"),
                              ({"by_item": True, "metric": "x"}, "不用再写 metric、by_item"), ({"call": "answer"}, "call 要写成 文件.函数"),
                              ({"call": "bot.reply"}, "找不到 bot.py"), ({"columns": ["answer"]}, "answer 不能给代码看"),
                              ({"agent": "def answer(text):\n    return text\n"}, "要 text，题目表里没有这一列。.+表里有 question"),
                              ({"agent": "def answer(question, answer):\n    return answer\n"}, "answer，这一列是标准答案"),
                              ({"agent": "def answer(q=1):\n    return q\n"}, "没有用到题目表里的列")):
            with self.subTest(message), self.assertRaisesRegex(StudyError, message):
                self.plan(**more)
        if sys.platform == "darwin":
            with self.assertRaisesRegex(StudyError, "放在你的用户文件夹里"):
                self.plan(questions="/usr/share/questions.csv")

    @unittest.skipUnless(sandbox.available(), "这台电脑没有可用的隔离环境")
    def test_command_line_says_what_the_questions_can_show(self):
        self.plan()
        for args in (("init", "-q", "-b", "main"), ("add", "."), ("commit", "-qm", "起点")):
            subprocess.run(["git", "-C", self.root, "-c", "user.name=t", "-c", "user.email=t@example.com", *args], check=True)
        (self.root / "agent.py").write_text(AGENT.format(level=.8), encoding="utf-8")
        subprocess.run(["git", "-C", self.root, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qam", "真的更好"], check=True)
        args = Namespace(command="audit", plan=self.root / "plan.json", span="HEAD~1..HEAD", no_isolation=False, untangle=False)
        with redirect_stdout(StringIO()) as out, redirect_stderr(StringIO()) as err:
            self.assertEqual(handle(args, self.journal), 0, err.getvalue())
        self.assertIn("80 道用来找改进，复验最多 240 道，精简版另用 80 道。大约能认出 10 个百分点以上的提升。", out.getvalue())
        self.assertIn("questions.csv 也在仓库里，写这些提交的 AI 可能见过答案", out.getvalue())


if __name__ == "__main__":
    unittest.main()
