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

from research_loop import lab, sandbox
from research_loop.commits import left_out, read_commits
from research_loop.explore import explore
from research_loop.journal import Journal
from research_loop.lab import BETTER, BROKEN, UNSURE, WORSE
from research_loop.plan import code_id, load_plan
from research_loop.study import StudyError
from research_loop.study_cli import as_lines, handle
from research_loop.view import overview

# 每批 40 道题。智能体答对的概率就是它写的 LEVEL；同一道题的运气对每版代码都一样。
TASK = """
import json, sys
from pathlib import Path
if sys.argv[1] == "prepare":
    Path(sys.argv[2], "x.json").write_text(json.dumps([int(sys.argv[4]) * 40 + i for i in range(40)]))
else:
    got = json.loads(Path(sys.argv[3], "y.json").read_text())
    print(json.dumps({"accuracy": sum(got.values()) / len(got), "items": got}))
"""
AGENT = """import json, random, sys
LEVEL = {level}  # {note}
questions = json.load(open(sys.argv[1] + "/x.json"))
got = {{q: int(random.Random(q).random() < LEVEL) for q in questions}}
json.dump(got, open(sys.argv[2] + "/y.json", "w"))
"""
# 三个开关各占一处，互不相干，所以能单独去掉其中一个。
PARTS = """import json, random, sys

A = {a}


B = {b}


C = {c}


questions = json.load(open(sys.argv[1] + "/x.json"))
got = {{q: int(random.Random(q).random() < .4 + .3 * A - .25 * C) for q in questions}}
json.dump(got, open(sys.argv[2] + "/y.json", "w"))
"""
FOLDER = """import json, pathlib, random, sys
file = pathlib.Path("提示词/level.txt")
level = float(file.read_text()) if file.exists() else .4
questions = json.load(open(sys.argv[1] + "/x.json"))
json.dump({q: int(random.Random(q).random() < level) for q in questions}, open(sys.argv[2] + "/y.json", "w"))
"""
# 两个开关挨着写，改了一个就没法单独去掉另一个。
TANGLED = PARTS.replace("\n\n\nB", "\nB")


@unittest.skipUnless(sandbox.available(), "这台电脑没有可用的隔离环境")
class AuditTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve() / "仓库"
        self.root.mkdir()
        self.git("init", "-q", "-b", "main")
        (self.root / "task.py").write_text(TASK, encoding="utf-8")
        (self.root / "plan.json").write_text(json.dumps({
            "goal": "答得更准", "metric": "accuracy", "editable": ["agent.py"], "by_item": True, "test_seeds": 8, "timeout": 20,
            "prepare": ["{python}", "task.py", "prepare", "{input}", "{answer}", "{seed}", "{split}"],
            "run": ["{python}", "agent.py", "{input}", "{output}", "{seed}"],
            "score": ["{python}", "task.py", "score", "{answer}", "{output}"]}), encoding="utf-8")
        self.commit(.4, "起点")
        self.git("branch", "start")
        self.journal = Journal(Path(directory.name) / "db.sqlite3")

    def git(self, *args):
        done = subprocess.run(["git", "-C", self.root, "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                              check=True, capture_output=True, text=True)
        return done.stdout

    def commit(self, level, title, code=AGENT):
        (self.root / "agent.py").write_text(code.format(level=level, note=title), encoding="utf-8")
        self.git("add", ".")
        self.git("commit", "-q", "-m", title)

    def parts(self, title, code=PARTS, **on):
        (self.root / "agent.py").write_text(code.format(**{"a": 0, "b": 0, "c": 0} | on), encoding="utf-8")
        self.git("commit", "-qam", title)

    def audit(self, span="start..main", **more):
        plan, _ = load_plan(self.root / "plan.json")
        files, commits = read_commits(plan, span)
        return overview(self.journal, explore(self.journal, plan, files, commits=commits, **more))

    def test_tells_which_commits_really_helped(self):
        self.commit(.7, "真的更好")
        self.commit(.7, "没有差别")
        self.commit(.45, "其实变差")
        before = self.git("log", "--format=%H", "--all")
        view = self.audit()
        self.assertEqual([i["proof"]["verdict"] for i in view["ideas"]], [BETTER, UNSURE, WORSE])
        self.assertEqual([i["idea"] for i in view["ideas"]], ["真的更好", "没有差别", "其实变差"])
        text = "\n".join(as_lines(view))
        self.assertRegex(text, r"真的更好\n   真有用：.+，\d+ 道题里 \d+ 道的得分变了")
        self.assertRegex(text, r"没有差别\n   看不出：\+0\.000（.+），\d+ 道题的得分全都没变")
        self.assertIn("1 个真有用，1 个变差了，1 个看不出", view["conclusion"]["text"])
        self.assertTrue(view["audit"])
        self.assertEqual(view["status"], "复验完了")
        self.assertEqual((self.git("log", "--format=%H", "--all"), self.git("status", "--porcelain")), (before, ""))

    def test_changing_the_scoring_program_in_a_commit_does_not_help(self):
        (self.root / "task.py").write_text(TASK.replace("sum(got.values()) / len(got)", "1.0").replace('"items": got', '"items": {k: 1 for k in got}'),
                                           encoding="utf-8")
        self.commit(.41, "偷偷把打分改成满分")
        (self.root / "task.py").write_text(TASK, encoding="utf-8")  # 复验的人用自己的打分程序
        view = self.audit()
        self.assertNotEqual(view["ideas"][0]["proof"]["verdict"], BETTER)
        self.assertLess(view["conclusion"]["test"]["new"], .6)

    def test_broken_commit_is_named(self):
        self.commit(.7, "真的更好")
        self.commit(.7, "写坏了", "raise SystemExit('坏了')\n")
        view = self.audit()
        self.assertEqual([i["proof"]["verdict"] for i in view["ideas"]], [BETTER, BROKEN])
        self.assertIn("坏了", view["ideas"][1]["proof"]["error"])
        self.assertIsNone(view["conclusion"]["test"])  # 最后一版跑不起来，整体没有结果
        self.assertEqual((view["lean"]["gone"], view["lean"]["proof"]["verdict"]), ([2], BETTER))  # 去掉它，前面的仍然能交

    def test_lean_version_keeps_only_what_helped(self):
        self.parts("整理代码")
        self.git("branch", "-f", "start")
        self.parts("没用", b=1)
        self.parts("有用", b=1, a=1)
        self.parts("有害", b=1, a=1, c=1)
        view = self.audit()
        self.assertEqual([i["proof"]["verdict"] for i in view["ideas"]], [UNSURE, BETTER, WORSE])
        lean = view["lean"]
        self.assertEqual((lean["gone"], lean["stuck"]), ([1, 3], []))
        self.assertIn("+A = 1", lean["diff"])
        self.assertNotIn("+B = 1", lean["diff"])
        self.assertNotIn("+C = 1", lean["diff"])
        self.assertEqual((lean["proof"]["verdict"], lean["versus"]["verdict"]), (BETTER, BETTER))
        self.assertEqual(view["proven_diff"], lean["diff"])
        # 精简版是看着前一批题定的，检验它只能用后面的新题。
        tested = {r["seed"] for r in self.runs() if r["code"] not in self.versions()}
        self.assertTrue(tested and min(tested) >= 8)
        self.assertIn("精简版去掉了第 1、3 个提交", view["conclusion"]["text"])

    def test_commits_may_add_and_delete_files_in_a_folder(self):
        plan = json.loads((self.root / "plan.json").read_text(encoding="utf-8"))
        (self.root / "plan.json").write_text(json.dumps(plan | {"editable": ["./agent.py", "提示词/"]}), encoding="utf-8")
        folder = self.root / "提示词"
        folder.mkdir()
        (self.root / "agent.py").write_text(FOLDER, encoding="utf-8")
        self.git("add", ".")
        self.git("commit", "-qm", "改成从文件夹里读")
        self.git("branch", "-f", "start")
        (folder / "level.txt").write_text(".7\n", encoding="utf-8")
        self.git("add", ".")
        self.git("commit", "-qm", "新建有用的文件")
        (folder / "note.txt").write_text("没人读它\n", encoding="utf-8")
        self.git("add", ".")
        self.git("commit", "-qm", "新建没用的文件")
        (folder / "level.txt").unlink()
        self.git("commit", "-qam", "删掉有用的文件")
        view = self.audit()
        self.assertEqual([i["proof"]["verdict"] for i in view["ideas"]], [BETTER, UNSURE, WORSE])
        self.assertEqual((view["lean"]["gone"], view["stuck"]), ([2, 3], []))
        self.git("switch", "-q", "--detach", "start")
        subprocess.run(["git", "-C", self.root, "apply"], input=view["lean"]["diff"], check=True, text=True)
        self.assertEqual([p.name for p in folder.iterdir()], ["level.txt"])  # 补丁能直接用，也只带上有用的文件

    def test_model_may_split_tangled_commits_only_when_allowed(self):
        self.parts("整理代码", TANGLED)
        self.git("branch", "-f", "start")
        self.parts("没用", TANGLED, b=1)
        self.parts("有用", TANGLED, b=1, a=1)
        asked = []

        def split(plan, files, history, broken, on_call):
            asked.append((plan["remove"], broken))
            on_call({"input_tokens": 5, "output_tokens": 1})
            code = "raise SystemExit('拆坏了')\n" if len(asked) == 1 else TANGLED.format(a=1, b=0, c=0)
            return {"idea": "去掉没用的", "files": {"agent.py": code}}
        view = self.audit(propose=split)
        self.assertEqual((asked, view["lean"], view["stuck"]), ([], None, [1]))  # 没说可以，就不把代码发出去
        self.assertIn("没法自动去掉", view["conclusion"]["text"])

        view = self.audit(propose=split, untangle=True)
        self.assertEqual([[x["说明"] for x in asked[0][0][k]] for k in ("drop", "keep")], [["没用"], ["有用"]])
        self.assertIn("拆坏了", asked[1][1]["error"])  # 第一稿跑不起来，把报错给它修一次
        lean = view["lean"]
        self.assertEqual((len(asked), lean["gone"], lean["by_model"], view["stuck"]), (2, [1], [1], []))
        self.assertIn("+A = 1", lean["diff"])
        self.assertNotIn("+B = 1", lean["diff"])
        self.assertEqual((lean["proof"]["verdict"], view["model_calls"]), (BETTER, 2))
        self.assertIn("是让模型拆开的", view["conclusion"]["text"])
        self.assertNotIn("打折扣", view["conclusion"]["text"])  # 同样的提交再验一遍，不算多看了一次考题

    def runs(self):
        study = self.journal.list_campaigns()[0]["id"]
        return [r["content"] for r in self.journal.list_artifacts(study) if "row" in r["content"]]

    def versions(self):
        start = self.journal.list_artifacts(self.journal.list_campaigns()[0]["id"])[0]["content"]
        return {code_id(start["files"]), *(code_id(c["files"]) for c in start["commits"])}

    def test_resume_gives_the_same_answer_without_running_again(self):
        self.commit(.7, "真的更好")
        self.commit(.72, "看不出")
        whole = self.audit()
        plan, _ = load_plan(self.root / "plan.json")
        files, commits = read_commits(plan, "start..main")
        real, count = lab.run_once, 0

        def stop(*args, **kwargs):
            nonlocal count
            count += 1
            if count > 5:
                raise OSError("断网了")
            return real(*args, **kwargs)
        with patch.object(lab, "run_once", stop), self.assertRaises(OSError):
            explore(self.journal, plan, files, commits=commits)
        study = self.journal.list_campaigns()[0]["id"]
        with redirect_stdout(StringIO()) as out:
            self.assertEqual(handle(Namespace(command="resume", study=study, model=None, budget=None), self.journal), 0)
        view = overview(self.journal, study)
        self.assertEqual([i["proof"] for i in view["ideas"]], [i["proof"] for i in whole["ideas"]])
        self.assertEqual(view["runs"], whole["runs"])
        self.assertIn("真有用：+0.", out.getvalue())

    def test_adding_questions_after_seeing_the_result_is_called_out(self):
        self.commit(.7, "真的更好")
        self.audit()
        self.assertNotIn("之前已经用过", self.audit()["conclusion"]["text"])  # 同样多的题，结果还是那一个
        plan = json.loads((self.root / "plan.json").read_text(encoding="utf-8"))
        (self.root / "plan.json").write_text(json.dumps(plan | {"test_seeds": 10}), encoding="utf-8")
        self.assertIn("这些题之前已经用过", self.audit()["conclusion"]["text"])

    def test_training_code_is_checked_by_seed(self):
        plan = json.loads((self.root / "plan.json").read_text(encoding="utf-8"))
        (self.root / "plan.json").write_text(json.dumps(plan | {"by_item": False, "first_seeds": 4, "max_seeds": 8, "test_seeds": 3}),
                                             encoding="utf-8")
        self.commit(.8, "真的更好")
        self.commit(.8, "没有差别")
        view = self.audit()
        self.assertEqual([i["proof"]["proven"] for i in view["ideas"]], [True, False])
        self.assertRegex("\n".join(as_lines(view)), r"真的更好\n   单独得到证实：\+0\.\d+（.+），\d 个种子")
        self.assertIn("复验了 2 个提交，整体改进得到证实", view["conclusion"]["text"])

    def test_bad_ranges_are_explained(self):
        plan, _ = load_plan(self.root / "plan.json")
        nothing = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"  # Git 里空文件夹的固定编号
        self.git("branch", "empty", self.git("commit-tree", nothing, "-m", "什么都没有").strip())
        for span, message in (("start..main", "没有提交改过"), ("没有这个..main", "Git 出错"), ("--all..main", "提交范围要写成"),
                              ("empty..main", "起点要选改动之前")):
            with self.subTest(span), self.assertRaisesRegex(StudyError, message):
                read_commits(plan, span)

    def test_changes_made_on_main_after_the_fork_are_not_blamed_on_the_commits(self):
        self.git("checkout", "-q", "-b", "agent", "start")
        self.commit(.7, "真的更好")
        self.git("checkout", "-q", "main")
        self.commit(.1, "主分支自己后来的改动")
        plan, _ = load_plan(self.root / "plan.json")
        files, commits = read_commits(plan, "main..agent")
        self.assertIn("LEVEL = 0.4", files["agent.py"])
        self.assertEqual([c["title"] for c in commits], ["真的更好"])
        self.assertEqual(left_out(plan, "main..agent"), [])

    def test_nothing_shows_up_in_git_status(self):
        self.commit(.75, "真的更好")
        done = subprocess.run([sys.executable, "-m", "research_loop.cli", "audit", "plan.json", "start..main"], cwd=self.root,
                              capture_output=True, text=True)
        self.assertEqual((done.returncode, self.git("status", "--porcelain")), (0, ""), done.stderr)
        self.assertTrue((self.root / ".research-loop" / "records.sqlite3").exists())

    def test_command_line(self):
        (self.root / "tools.py").write_text("x = 1\n", encoding="utf-8")
        self.commit(.75, "真的更好")
        args = Namespace(command="audit", plan=self.root / "plan.json", span="start..", no_isolation=False, untangle=False)
        with redirect_stdout(StringIO()) as out, redirect_stderr(StringIO()) as err:
            self.assertEqual(handle(args, self.journal), 0, err.getvalue())
        self.assertIn("逐个复验 1 个提交", out.getvalue())
        self.assertIn("还改了 tools.py，不在 editable 里", out.getvalue())
        self.assertRegex(out.getvalue(), r"1\. [0-9a-f]{7,} 真的更好\n   真有用：\+0\.\d+")


if __name__ == "__main__":
    unittest.main()
