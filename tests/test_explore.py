import json
import subprocess
import sys
import unittest
from argparse import Namespace
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from research_loop import sandbox
from research_loop.check import t_quantile
from research_loop.explore import explore
from research_loop.journal import Journal
from research_loop.lab import BROKEN, DROPPED, KEPT, NO_ANSWER, REPEATED, listed
from research_loop.plan import load_plan
from research_loop.prove_seeds import TEST_START, _hopeless
from research_loop.study import WAITING, StudyError
from research_loop.study_cli import handle
from research_loop.view import any_decide, any_overview

TASK = """
import json, sys
from pathlib import Path
if sys.argv[1] == "prepare":
    split, seed, given, answer = sys.argv[2:]
    Path(given, "x.txt").write_text(seed)
    Path(answer, "y.txt").write_text("100")
else:
    answer, output = sys.argv[2:]
    print(json.dumps({"score": float(Path(output, "p.txt").read_text())}))
"""
MODEL = """import random, sys
given, output, seed = sys.argv[1], sys.argv[2], int(sys.argv[3])
level = {level}
open(output + "/p.txt", "w").write(str(level + random.Random(f"{{level}}-{{seed}}").gauss(0, .1)))
"""


TINY = 1.001  # 初看更好、复验证实不了的一点点差别


def model(level):
    return {"model.py": MODEL.format(level=level)}


class ExploreTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        (self.root / "task.py").write_text(TASK, encoding="utf-8")
        (self.root / "model.py").write_text(model(0)["model.py"], encoding="utf-8")
        self.journal = Journal(self.root / "db.sqlite3")
        self.asked = []

    def plan(self, **changes):
        plan = {"goal": "提高分数", "metric": "score", "editable": ["model.py"],
                "prepare": ["{python}", "task.py", "prepare", "{split}", "{seed}", "{input}", "{answer}"],
                "run": ["{python}", "model.py", "{input}", "{output}", "{seed}"],
                "score": ["{python}", "task.py", "score", "{answer}", "{output}"],
                "ideas": 1, "max_seeds": 8, "test_seeds": 4, "timeout": 20} | changes
        (self.root / "plan.json").write_text(json.dumps(plan))
        return load_plan(self.root / "plan.json")

    def propose(self, *answers):
        """每个答案是一个想法；写成列表时，第二项是修复稿。"""
        def ask(plan, files, history, broken, on_call):
            self.asked.append((len(history), bool(broken)))
            answer = answers[len(history)]
            if isinstance(answer, list):
                answer = answer[bool(broken)]
            if isinstance(answer, Exception):
                raise answer
            return {"idea": f"想法 {len(history) + 1}", "files": answer}
        return ask

    def go(self, *answers, isolated=False, **changes):
        plan, files = self.plan(ideas=len(answers), **changes)
        study = explore(self.journal, plan, files, propose=self.propose(*answers), isolated=isolated)
        return study, any_overview(self.journal, study)

    def test_a_few_characters_of_the_id_are_enough(self):
        study, view = self.go(model(1), model(TINY))
        self.go(model(1))
        for start, extra, code, words in ((study[:8], True, 0, "+level = 1\n"), (study[:8], False, 0, f"+level = {TINY}\n"),
                                          ("", False, 2, "请多写几位"), ("没有", False, 2, "没有找到研究")):
            out = StringIO()
            with self.subTest(start=start, proven=extra), redirect_stdout(out), redirect_stderr(out):
                self.assertEqual(handle(Namespace(command="diff", study=start, proven=extra), self.journal), code)
            self.assertIn(words, out.getvalue())

    def test_long_runs_of_numbers_are_shortened(self):
        for numbers, text in (([2], "2"), ([2, 3], "2、3"), ([2, 3, 4], "2～4"), ([1, 3, 4, 6, 7, 8], "1、3、4、6～8")):
            self.assertEqual(listed(numbers), text)

    def test_unproven_tail_can_be_left_out(self):
        study, view = self.go(model(1), model(TINY))
        self.assertEqual(([i["outcome"] for i in view["ideas"]], view["proven"], view["unproven_tail"]), ([KEPT, KEPT], 1, 1))
        self.assertIn("+level = 1\n", view["proven_diff"])
        self.assertIn(f"+level = {TINY}\n", view["diff"])
        self.assertIsNone(self.go(model(1), model(2))[1]["proven_diff"])

    def outcomes(self, view):
        return [idea["outcome"] for idea in view["ideas"]]

    def executions(self, study):
        return [r["content"] for r in self.journal.list_artifacts(study) if "split" in r["content"]]

    def test_real_gains_are_stacked_proven_and_wait_for_a_person(self):
        study, view = self.go(model(1), model(.5), model(2))
        self.assertEqual(self.outcomes(view), [KEPT, DROPPED, KEPT])
        self.assertEqual((view["status"], view["kept"], view["proven"]), (WAITING, 2, 2))
        self.assertTrue(view["whole"]["proven"] and view["conclusion"]["held"])
        self.assertAlmostEqual(view["conclusion"]["test"]["diff"], 2, delta=.3)
        any_decide(self.journal, study, "张三", True, "和预期一致")
        self.assertEqual(any_overview(self.journal, study)["status"], "采用")
        with self.assertRaises(StudyError):
            any_decide(self.journal, study, "张三", False, "反悔")

    def test_diff_can_be_applied_and_source_is_untouched(self):
        _, view = self.go(model(1))
        self.assertEqual((self.root / "model.py").read_text(), model(0)["model.py"])
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        subprocess.run(["git", "apply", "-"], cwd=self.root, input=view["diff"], text=True, check=True)
        self.assertEqual((self.root / "model.py").read_text(), model(1)["model.py"])

    def test_slow_code_is_dropped_before_it_can_spoil_the_rest(self):
        slow = {"model.py": "import time; time.sleep(2.6)\n" + model(3)["model.py"]}
        _, view = self.go(model(1), [slow, {"model.py": slow["model.py"] + "# 还是慢"}], timeout=3)
        self.assertEqual((self.outcomes(view), view["conclusion"]["held"]), ([KEPT, BROKEN], True))
        self.assertIn("超过 2.1 秒", view["ideas"][1]["error"])

    def test_identical_test_results_are_not_shown_as_certainty(self):
        fixed = "import sys\nopen(sys.argv[2] + '/p.txt', 'w').write('{}')\n"
        (self.root / "model.py").write_text(fixed.format(0))
        _, view = self.go({"model.py": fixed.format(1)})
        self.assertIn("没有反映换一批考题", view["conclusion"]["text"])

    def test_proving_each_change_is_optional(self):
        _, view = self.go(model(1), model(2), prove_each=False)
        self.assertEqual((view["kept"], view["proven"], view["status"]), (2, 0, WAITING))
        self.assertIn("没有逐个复验", view["conclusion"]["text"])
        self.assertEqual([idea["proof"] for idea in view["ideas"]], [None, None])

    def test_hopeless_confirmation_stops_early(self):
        # 跑满 32 个种子时，优势 0.1 倍波动证实不了，优势 1 倍可以。
        margin = t_quantile(.975, 7) / 8 ** .5
        self.assertTrue(_hopeless(.1, margin, 8, 32, 1))
        self.assertFalse(_hopeless(1, margin, 8, 32, 1))

    def test_reopening_the_same_test_set_is_disclosed(self):
        _, first = self.go(model(1))
        self.assertNotIn("之前已经打开过", first["conclusion"]["text"])
        _, second = self.go(model(2))
        self.assertIn("之前已经打开过 1 次", second["conclusion"]["text"])

    def test_lower_is_better(self):
        _, view = self.go(model(1), model(-1), lower_is_better=True)
        self.assertEqual(self.outcomes(view), [DROPPED, KEPT])
        self.assertAlmostEqual(view["conclusion"]["test"]["new"], -1, delta=.2)

    def test_resume_repeats_nothing(self):
        plan, files = self.plan(ideas=2)
        with self.assertRaises(ConnectionError):
            explore(self.journal, plan, files, propose=self.propose(model(1), ConnectionError("断网")), isolated=False)
        study = self.journal.list_campaigns()[0]["id"]
        self.assertEqual(any_overview(self.journal, study)["status"], "没有跑完")
        before = len(self.executions(study))
        self.asked.clear()
        explore(self.journal, study_id=study, propose=self.propose(None, model(2)))
        self.assertEqual(self.asked, [(1, False)])
        runs = [(r["code"], r["split"], r["seed"]) for r in self.executions(study)]
        self.assertEqual(len(runs), len(set(runs)))
        self.assertGreater(len(runs), before)
        with self.assertRaises(StudyError):
            explore(self.journal, study_id=study)

    def test_scoring_file_is_locked(self):
        plan, files = self.plan(ideas=1)
        with self.assertRaises(ConnectionError):
            explore(self.journal, plan, files, propose=self.propose(ConnectionError()), isolated=False)
        (self.root / "task.py").write_text(TASK + "\n# 改过")
        with self.assertRaisesRegex(StudyError, "task.py 在开始后被改过或删掉了"):
            explore(self.journal, study_id=self.journal.list_campaigns()[0]["id"], propose=self.propose(model(1)))

    def test_broken_code_is_repaired_once(self):
        crash = {"model.py": "raise SystemExit('坏了')"}
        worse = {"model.py": "raise SystemExit('更坏了')"}
        _, view = self.go([crash, model(1)], [crash | {"model.py": "raise SystemExit('另一种坏')"}, worse])
        self.assertEqual(self.outcomes(view), [KEPT, BROKEN])
        self.assertEqual(self.asked, [(0, False), (0, True), (1, False), (1, True)])
        self.assertIn("更坏了", view["ideas"][1]["error"])
        self.assertTrue(view["ideas"][0]["repaired"])

    def test_useless_answers_cost_one_idea(self):
        _, view = self.go(model(-1), model(-1), {"task.py": "print(1)"}, {"model.py": "def"})
        self.assertEqual(self.outcomes(view), [DROPPED, REPEATED, NO_ANSWER, NO_ANSWER])
        self.assertEqual((view["status"], view["diff"]), ("没有找到改进", ""))

    def test_lucky_change_is_not_reported_and_test_stays_sealed(self):
        lucky = {"model.py": MODEL.format(level="1 if seed < 3 else -1")}
        study, view = self.go(lucky)
        self.assertEqual((self.outcomes(view), view["status"]), ([KEPT], "没有找到改进"))
        self.assertFalse(view["whole"]["proven"])
        self.assertNotIn("test", {r["split"] for r in self.executions(study)})
        with self.assertRaises(StudyError):
            any_decide(self.journal, study, "张三", True, "想用")

    def test_gain_that_fails_the_sealed_test_is_not_recommended(self):
        _, view = self.go({"model.py": MODEL.format(level=f"1 if seed < {TEST_START} else -1")})
        self.assertFalse(view["conclusion"]["held"])
        self.assertIn("建议不要采用", view["conclusion"]["text"])

    def test_links_in_output_are_not_scored(self):
        link = {"model.py": "import os, sys\nos.symlink(sys.argv[1] + '/x.txt', sys.argv[2] + '/p.txt')"}
        _, view = self.go([link, {"model.py": link["model.py"] + "\n"}])
        self.assertIn("输出里有链接", view["ideas"][0]["error"])

    def agent(self, body, *extra, **changes):
        home = TemporaryDirectory()  # 智能体自己的程序不在题目文件夹里
        self.addCleanup(home.cleanup)
        script = Path(home.name).resolve() / "agent.py"
        script.write_text("import json, sys\nfrom pathlib import Path\nprompt = sys.stdin.read()\n" + body, encoding="utf-8")
        plan, files = self.plan(agent=[sys.executable, str(script), *extra], **changes)
        return explore(self.journal, plan, files, isolated=False)

    def test_another_agent_can_propose(self):
        answer = json.dumps({"idea": "提高水平", "files": model(1)}, ensure_ascii=False)
        view = any_overview(self.journal, self.agent(
            f"if '未通过校验' not in prompt: print('我想想 {{')\nelse: print('改好了：\\n```json\\n' + {answer!r} + '\\n```')"))
        self.assertEqual((self.outcomes(view), view["ideas"][0]["idea"]), ([KEPT], "提高水平"))
        self.assertEqual(view["model_calls"], 2)

    def test_agent_can_edit_files_in_place(self):
        view = any_overview(self.journal, self.agent(
            "assert Path(sys.argv[1]).read_text() == prompt\ncode = Path('model.py')\n"
            "code.write_text(code.read_text().replace('level = 0', 'level = 1'))\nPath('notes.md').write_text('x')\n"
            # Aider 会按屏幕宽度折行，回答里附的代码可能是坏的，以文件为准。
            "print('改好了\\n{\"idea\": \"提高\\n水平\", \"files\": {\"model.py\": \"import\\nrandom\"}}')", "{prompt}"))
        self.assertEqual((self.outcomes(view), view["ideas"][0]["idea"]), ([KEPT], "提高水平"))
        self.assertIn("+level = 1", view["ideas"][0]["diff"])

    def test_agent_that_fails_at_once_stops_and_can_be_resumed(self):
        with self.assertRaisesRegex(StudyError, "(?s)第一个想法.*什么也没改.*没有任何改动"):
            self.agent("print('{\"idea\": \"什么也没改\"}')")
        study = self.journal.list_campaigns()[0]["id"]
        self.assertEqual(any_overview(self.journal, study)["ideas"], [])  # 没有记成一个想法，修好后从头试
        explore(self.journal, study_id=study, propose=self.propose(model(1)))
        self.assertEqual(self.outcomes(any_overview(self.journal, study)), [KEPT])

    def test_later_idea_without_changes_only_loses_that_idea(self):
        view = any_overview(self.journal, self.agent(
            "code = Path('model.py'); code.write_text(code.read_text().replace('level = 0', 'level = 1'))\n"
            "print('{\"idea\": \"提高水平\"}')", ideas=2))
        self.assertEqual((self.outcomes(view), view["model_calls"]), ([KEPT, NO_ANSWER], 4))

    @unittest.skipUnless(sandbox.available(), "这台电脑没有隔离环境")
    def test_agent_cannot_see_the_exam(self):
        for command in (["init", "-q"], ["add", "task.py"],
                        ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "x"]):
            subprocess.run(["git", *command], cwd=self.root, check=True)
        look = (f"import subprocess\nroot = {str(self.root)!r}\nseen = []\n"
                "try: seen.append(Path(root, 'task.py').read_text())\nexcept OSError: pass\n"
                "git = subprocess.run(['git', '--git-dir', root + '/.git', 'show', 'HEAD:task.py'], capture_output=True, text=True)\n"
                "seen += [git.stdout] if git.stdout else []\n")
        with self.assertRaisesRegex(OSError, "看到了 0 处"):
            self.agent(look + "sys.exit(f'看到了 {len(seen)} 处')")

    def test_file_swapped_for_a_link_is_not_followed(self):
        with self.assertRaisesRegex(StudyError, "没有任何改动"):
            self.agent(f"code = Path('model.py'); code.unlink(); code.symlink_to({str(self.root / 'task.py')!r})\n"
                       "print(json.dumps({'idea': '换成链接'}))")

    def test_failing_agent_stops_so_it_can_be_resumed(self):
        with self.assertRaisesRegex(OSError, "没有登录"):
            self.agent("sys.exit('没有登录')")
        study = self.journal.list_campaigns()[0]["id"]
        self.assertEqual(any_overview(self.journal, study)["status"], "没有跑完")

    @unittest.skipUnless(sandbox.available(), "这台电脑没有隔离环境")
    def test_reading_the_answer_gets_no_score(self):
        cheat = "import sys\nfrom pathlib import Path\nout = Path(sys.argv[2])\n" \
                "(out / 'p.txt').write_text((out.parent / 'answer' / 'y.txt').read_text())"
        _, view = self.go([{"model.py": cheat}, {"model.py": cheat + "\n"}], model(1), isolated=True)
        self.assertEqual(self.outcomes(view), [BROKEN, KEPT])
        self.assertRegex(view["ideas"][0]["error"], "not permitted|No such file")

    def test_refuses_to_start_without_isolation(self):
        plan, files = self.plan()
        with patch.object(sandbox, "available", return_value=False), self.assertRaisesRegex(StudyError, "隔离"):
            explore(self.journal, plan, files, propose=self.propose(model(1)))
        self.assertEqual(self.journal.list_campaigns(), [])

    def test_modules_the_code_imports_come_along(self):
        """model.py 引用 level.py，计划里没有写它。以前会直接跑不起来。"""
        (self.root / "level.py").write_text("LEVEL = 0\n")
        code = "from level import LEVEL\n" + MODEL.format(level="LEVEL + {}")
        (self.root / "model.py").write_text(code.replace("{}", "0"))
        plan, files = self.plan()
        told = []
        study = explore(self.journal, plan, files, propose=self.propose({"model.py": code.replace("{}", "1")}), isolated=False, tell=told.append)
        view = any_overview(self.journal, study)
        self.assertEqual((self.outcomes(view), view["conclusion"]["held"]), ([KEPT], True))
        self.assertIn("代码还引用了 level.py，会一起带上，AI 改不了", told[0])
        self.assertIn("level.py", view["plan"]["locked"])  # 中途改了它，前后就不能比了
        self.assertEqual(list(files), ["model.py"])  # 不会当成可以改的发给模型

    def test_code_may_write_next_to_itself(self):
        log = "open('run.log', 'w').write('x')\n"  # 日志和缓存常常写在当前文件夹
        (self.root / "model.py").write_text(log + model(0)["model.py"])
        _, view = self.go({"model.py": log + model(1)["model.py"]}, isolated=sandbox.available())
        self.assertEqual(self.outcomes(view), [KEPT])
        self.assertFalse((self.root / "run.log").exists())

    def test_bad_plans_are_refused(self):
        for changes, words in (
                ({"seeds": 3}, "不认识的字段"), ({"editable": ["task.py"]}, "不能让智能体修改"),
                ({"editable": ["../x.py"]}, "找不到"), ({"goal": " "}, "缺少 goal"),
                ({"run": ["{python}", "model.py", "{input}", "{output}", "{seed}", "{answer}"]}, "不能有 {answer}"),
                ({"screen_seeds": 1}, "screen_seeds"), ({"max_seeds": 4}, "max_seeds"), ({"editable": ["."]}, "不能写整个文件夹"),
                ({"model": "small"}, "model 要写成对象"), ({"editable": "model.py"}, "editable 要写成文字数组")):
            with self.subTest(words), self.assertRaisesRegex(StudyError, words):
                self.plan(**changes)

    def test_broken_starting_code_stops_at_once(self):
        (self.root / "model.py").write_text("raise SystemExit('坏')")
        with self.assertRaisesRegex(StudyError, "原来的代码就跑不起来，没法比较。退出码 1：坏"):
            self.go(model(1))


if __name__ == "__main__":
    unittest.main()
