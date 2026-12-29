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
from research_loop.lab import BETTER, UNSURE
from research_loop.plan import load_plan
from research_loop.runner import run_once
from research_loop.study import StudyError
from research_loop.study_cli import handle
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
        self.assertIn("正确率 从 0.", view["conclusion"]["text"])

    @unittest.skipUnless(sandbox.available(), "这台电脑没有可用的隔离环境")
    def test_code_cannot_see_the_answers(self):
        plan, files = self.plan(CHEAT.format(table=str(self.root / "questions.csv")))
        self.assertEqual(run_once(plan, files, "test", 0)["value"], 0)
        self.assertEqual(run_once(plan, files, "test", 0, isolated=False)["value"], 1)  # 不隔离时真的偷得到

    @unittest.skipUnless(sandbox.available(), "这台电脑没有可用的隔离环境")
    def test_a_table_outside_the_folder_is_hidden_from_the_coding_agent(self):
        self.table(name="../secret.csv")
        plan, _ = self.plan(questions="../secret.csv")
        place = self.root.parent / "secret.csv"
        read = [sys.executable, "-c", f"print(open({str(place)!r}, encoding='utf-8').read())"]
        self.assertIn("答案", subprocess.run(read, capture_output=True, text=True).stdout)
        self.assertNotIn("答案", subprocess.run(sandbox.hide(read, [place]), capture_output=True, text=True).stdout)
        self.assertEqual(plan["prepare"][-1], "../secret.csv")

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

    def test_model_comes_in_as_ask(self):
        upstream = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
        upstream.lock, upstream.asked, upstream.status = threading.Lock(), [], 200
        threading.Thread(target=upstream.serve_forever, args=(0.05,), daemon=True).start()
        self.addCleanup(upstream.server_close)
        self.addCleanup(upstream.shutdown)
        model = {"name": "small", "key": "FAKE_KEY", "url": f"http://127.0.0.1:{upstream.server_port}"}
        with patch.dict(os.environ, {"FAKE_KEY": "k", "RESEARCH_MODEL_ENV": "", "NO_PROXY": "127.0.0.1"}):
            plan, files = self.plan("def answer(question, ask):\n    return ask('答：' + question, max_tokens=5)\n", model=model)
            row = run_once(plan, files, "test", 0, isolated=False)
        self.assertEqual((row["status"], row["model"]["calls"], len(row["items"])), ("ok", 20, 20), row.get("error"))
        body = upstream.asked[0][1]
        self.assertEqual((body["temperature"], body["max_tokens"], body["messages"][0]["content"][:3]), (0, 5, "答：q"))
        self.assertIn("一共最多问 240 次", plan["context"])

    def test_calling_the_function_the_wrong_way_is_explained(self):
        for code, message in (("def answer(question, ask):\n    return ask(question)\n", "计划里没有写 model，不能用 ask"),
                              ("def answer(text):\n    return text\n", "missing 1 required positional argument: 'text'"),
                              ("def reply(question):\n    return question\n", "has no attribute 'answer'")):
            with self.subTest(message):
                self.assertIn(message, run_once(*self.plan(code), "dev", 0, isolated=False)["error"])

    def test_missing_budget_is_pointed_out_before_anything_runs(self):
        (self.root / ".env").touch()
        args = Namespace(command="explore", plan=self.root / "plan.json", no_isolation=False)
        for more, count in (({}, 1), ({"budget": 1, "prices": {"input": 1, "cached": 1, "output": 1}}, 0)):
            self.plan(model={"name": "small", "key": "FAKE_KEY"} | more)
            with (self.subTest(more), patch.dict(os.environ, {"FAKE_KEY": "k", "RESEARCH_MODEL_ENV": str(self.root / ".env")}),
                  patch("research_loop.study_cli.explore", side_effect=StudyError("到这里就够了")),
                  redirect_stdout(StringIO()) as out, redirect_stderr(StringIO()) as err):
                self.assertEqual(handle(args, self.journal), 2)
                self.assertIn("到这里就够了", err.getvalue())
                self.assertEqual(out.getvalue().count("没有写 budget"), count)

    def test_problems_are_explained(self):
        (self.root / "empty.csv").write_text("question,answer\n" + "q,\n" * 200, encoding="utf-8")
        (self.root / "gbk.csv").write_text("question,answer\n" + "问题,答案\n" * 200, encoding="gbk")
        self.table(90, "few.csv")
        for more, message in (({"questions": "few.csv"}, "只有 90 道题"), ({"questions": "empty.csv"}, "第 1 道题没有 answer"),
                              ({"questions": "gbk.csv"}, "UTF-8"), ({"questions": "no.csv"}, "读不出来"),
                              ({"readable": ["questions.csv"]}, "不能放进 editable 或 readable"),
                              ({"by_item": True, "metric": "x"}, "不用再写 metric、by_item")):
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
