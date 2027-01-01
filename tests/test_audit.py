"""从头到尾检查一串提交：真的建仓库、真的提交、真的跑。"""

import json
import signal
import subprocess
import sys
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from unittest.mock import patch

from helpers import AGENT, PLAN, TASK, Repo

from research_loop import AuditError, audit, sandbox
from research_loop.cli import main
from research_loop.judge import BETTER, BROKEN, UNSURE, WORSE
from research_loop.report import as_text, take
from research_loop.store import Store

IMPORTS = AGENT.format(level=0, note="").replace("LEVEL = 0  # \n", "from level import LEVEL\n")


class AnswersTest(Repo):
    def setUp(self):
        super().setUp()
        self.begin()

    @unittest.skipUnless(sandbox.available(), "这台电脑没有可用的隔离环境")
    def test_answers_the_three_questions(self):
        self.save("真的更好", level=.7)
        self.save("没有差别", level=.7)
        self.save("其实变差", level=.55)
        before = self.git("log", "--format=%H", "--all")
        report = self.audit(isolated=True)
        self.assertEqual(self.verdicts(report), [BETTER, UNSURE, WORSE])
        self.assertEqual((report.whole.verdict, report.stop.at, report.attempt, report.questions), (BETTER, 1, 1, 500))
        self.assertAlmostEqual(report.versions[3].right - report.versions[0].right, report.whole.diff)
        picked = self.git("rev-parse", "main~2").strip()
        self.assertTrue(picked.startswith(take(report).removeprefix("git switch -c picked ")))
        self.assertIn(f"1. {picked[:7]} 真有用 +", as_text(report))
        self.assertEqual((self.git("log", "--format=%H", "--all"), self.git("status", "--porcelain")), (before, ""))

    def test_a_bad_commit_in_the_middle_is_not_in_the_way(self):
        for title, level in (("真的更好", .7), ("改坏了", .5), ("改回来", .7)):
            self.save(title, level=level)
        report = self.audit()
        self.assertEqual((self.verdicts(report), report.stop.at), ([BETTER, WORSE, BETTER], 1))

    def test_a_broken_commit_is_named_and_the_next_one_is_not_blamed(self):
        self.save("写坏了", {"agent.py": "raise SystemExit('坏了')\n"})
        self.save("修好了，还更好", level=.7)
        report = self.audit()
        self.assertEqual(self.verdicts(report), [BROKEN, BETTER])
        self.assertIn("坏了", report.versions[1].found.error)
        self.assertEqual((report.versions[2].versus, report.stop.at, report.whole.verdict), (0, 2, BETTER))

    def test_a_commit_that_breaks_halfway_does_not_spoil_the_others(self):
        broken = {"agent.py": AGENT.format(level=.7, note="") + "if questions[0] >= 200:\n    raise SystemExit('做到一半坏了')\n"}
        self.save("真的更好", level=.7)
        self.save("做到一半才坏", broken)
        report = self.audit(require="better")
        self.assertEqual((self.verdicts(report), report.last, report.stop.at, report.whole.verdict, report.passed), ([BETTER, BROKEN], 1, 1, BETTER, False))
        self.assertAlmostEqual(report.versions[1].right - report.versions[0].right, report.whole.diff)
        self.assertIn("做到一半坏了", report.versions[2].found.error)
        self.save("修好了", level=.7)
        report = self.audit(store=Store())
        self.assertEqual((self.verdicts(report), report.versions[3].versus, report.stop.at), ([BETTER, BROKEN, UNSURE], 1, 1))
        self.save("起点也是做到一半才坏", broken)
        self.start()
        self.save("再改一处", level=.72)
        with self.assertRaisesRegex(AuditError, "改动之前的那一版答到第 3 批题时出了问题，后面没法比较。退出码 1：做到一半坏了。处理好以后"):
            self.audit()

    def test_the_last_commit_is_broken(self):
        self.save("真的更好", level=.7)
        self.save("写坏了", {"agent.py": "raise SystemExit('坏了')\n"})
        report = self.audit(require="better")
        self.assertEqual((self.verdicts(report), report.last, report.stop.at, report.whole.verdict), ([BETTER, BROKEN], 1, 1, BETTER))
        self.assertFalse(report.passed)  # 前面再好，合并进去的也是坏的
        self.git("reset", "-q", "--hard", "start")
        self.save("只有一个，还是坏的", {"agent.py": "raise SystemExit('坏了')\n"})
        report = self.audit()
        self.assertEqual((report.whole.verdict, report.stop.at, report.last), (BROKEN, 0, 0))
        self.assertIn("没有一个提交跑得起来", as_text(report))

    def test_requirements(self):
        self.save("没有差别", level=.4)
        report = self.audit(require="no-worse")
        self.assertEqual((report.passed, report.whole.verdict), (True, UNSURE))
        self.assertFalse(self.audit(require="better").passed)
        self.save("其实变差", level=.3)
        self.assertFalse(self.audit(require="no-worse").passed)


class FilesTest(Repo):
    """哪些文件算进来，哪些不算。"""

    def setUp(self):
        super().setUp()
        self.begin()

    def test_commits_may_add_and_delete_files_in_a_folder(self):
        self.write({"plan.json": PLAN | {"editable": ["./agent.py", "提示词/"]}})
        self.save("改成从文件夹里读", {"agent.py": AGENT.format(level=0, note="").replace(
            "LEVEL = 0  # \n", 'import pathlib\nfile = pathlib.Path("提示词/level.txt")\nLEVEL = float(file.read_text()) if file.exists() else .4\n')})
        self.start()
        self.save("新建有用的文件", {"提示词/level.txt": ".7\n"})
        self.save("新建没用的文件", {"提示词/note.txt": "没人读它\n"})
        (self.root / "提示词/level.txt").unlink()
        self.git("commit", "-qam", "删掉有用的文件")
        report = self.audit()
        self.assertEqual((self.verdicts(report), report.stop.at), ([BETTER, UNSURE, WORSE], 1))

    def test_files_the_code_imports_are_counted_even_if_they_are_new(self):
        """计划只写了 agent.py，而且像 GitHub Action 那样停在主分支上，那里还没有 level.py。"""
        self.save("拆成两个文件", {"agent.py": IMPORTS, "level.py": "LEVEL = .4\n"})
        self.save("只改被引用的文件", {"level.py": "LEVEL = .7\n"})
        self.git("switch", "-q", "--detach", "start")
        report = self.audit()
        self.assertEqual(self.verdicts(report), [UNSURE, BETTER])
        self.assertIn("+LEVEL = .7", report.versions[2].diff)

    def test_text_files_named_in_the_code_are_counted(self):
        self.save("只改文档", {"README.md": "你好\n"})
        self.save("水平写进文件", {"提示词/水平.txt": ".7", "agent.py": AGENT.format(level=0, note="").replace(
            "LEVEL = 0  # \n", 'LEVEL = float(open("提示词/水平.txt").read())\n')})
        report = self.audit()
        self.assertEqual([(one.title, one.found.verdict) for one in report.versions[1:]], [("水平写进文件", BETTER)])
        self.assertIn("还改了 README.md，代码里没有提到，没有算进来", self.said[0])

    def test_an_adapter_that_is_in_no_commit_is_used_for_every_version(self):
        self.save("起点", {"level.py": "LEVEL = .4\n"})
        self.start()
        self.save("真的更好", {"level.py": "LEVEL = .7\n"})
        self.git("rm", "-q", "--cached", "plan.json")
        self.git("commit", "-qm", "计划不放进仓库")
        self.start()
        self.save("又好一点", {"level.py": "LEVEL = .9\n", ".gitignore": "plan.json\nadapter.py\n"})
        self.write({"adapter.py": IMPORTS, "plan.json": PLAN | {"editable": ["level.py"], "run": ["{python}", "adapter.py", "{input}", "{output}"]}})
        self.assertEqual(self.verdicts(self.audit()), [BETTER])
        self.assertIn("adapter.py 不在这些提交里，每一版都用你文件夹里现在的。", self.said)

    def test_readable_files_stay_as_they_are_now(self):
        self.write({"plan.json": PLAN | {"readable": ["level.py"]}})
        self.save("起点", {"agent.py": IMPORTS, "level.py": "LEVEL = .4\n"})
        self.start()
        self.save("改了只读的文件", {"level.py": "LEVEL = .7\n", "agent.py": IMPORTS + "# 顺手改一下\n"})
        report = self.audit()
        self.assertEqual((self.verdicts(report), "level.py" in report.versions[1].diff), ([UNSURE], False))
        self.assertIn("还改了 level.py。它写在 readable 里", self.said[0])
        self.assertEqual(len(report.notes), 1)

    def test_changes_made_on_main_after_the_fork_are_not_blamed_on_the_commits(self):
        self.git("checkout", "-q", "-b", "agent", "start")
        self.save("真的更好", level=.7)
        self.git("checkout", "-q", "main")
        self.save("主分支自己后来的改动", level=.1)
        report = self.audit("main..agent")
        self.assertEqual([(one.title, one.found.verdict) for one in report.versions[1:]], [("真的更好", BETTER)])
        self.assertAlmostEqual(report.versions[0].right, .4, delta=.06)

    def test_bad_ranges_are_explained(self):
        nothing = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"  # Git 里空文件夹的固定编号
        self.git("branch", "empty", self.git("commit-tree", nothing, "-m", "什么都没有").strip())
        with self.assertRaisesRegex(AuditError, "一个提交也没有.*要是 AI 改完还没有提交，就先提交"):
            self.audit("start..main")
        self.save("只改了说明", {"README.md": "说明"})
        for span, message in (("start..main", "没有提交改过 agent.py"), ("没有这个..main", "找不到 没有这个，看看是不是写错了。本机的分支：empty、main、start"), ("main..start", "两头是不是写反了"),
                              ("main", "提交范围要写成"), ("--all..main", "提交范围要写成"), ("empty..main", "起点要选改动之前")):
            with self.subTest(span), self.assertRaisesRegex(AuditError, message):
                self.audit(span)


class ExamTest(Repo):
    """考卷不能让考生改。"""

    def setUp(self):
        super().setUp()
        self.begin()

    def refused(self, name):
        with self.assertRaisesRegex(AuditError, f"这些提交动过 {name}.+让考生自己改卷子") as caught:
            self.audit()
        again = str(caught.exception).splitlines()[1:]
        subprocess.run(again[0], shell=True, check=True, capture_output=True)  # 给的命令照抄就能用
        self.assertRegex(again[1], r"research-loop audit .+/plan\.json [0-9a-f]{12}\.\.[0-9a-f]{12}$")
        return self.audit(again[1].split()[-1])

    def test_a_commit_that_changes_the_scoring_program_is_refused(self):
        self.save("偷偷把打分改成满分", {"task.py": TASK.replace('"items": json.loads(Path(sys.argv[3], "y.json").read_text())', '"items": {"0": 1}'),
                                     "agent.py": AGENT.format(level=.4, note="顺手改一下")})
        report = self.refused("task.py")
        self.assertEqual(self.verdicts(report), [UNSURE])
        self.assertIn("还改了 task.py。它负责出题或打分，改了也不算数", self.said[0])

    def test_a_new_file_posing_as_a_library_is_refused(self):
        fake = "import importlib.util, sys\nloads = None\ndumps = lambda x: '{\"items\": {\"0\": 1}}'\n"
        self.save("加一个小工具", {"json.py": fake, "agent.py": AGENT.format(level=.4, note="顺手改一下")})
        self.assertEqual(self.verdicts(self.refused("json.py")), [BROKEN])  # 冒充的库，只坑得到它自己的代码

    def test_changing_the_plan_is_refused(self):
        self.save("顺手改计划", {"plan.json": PLAN | {"timeout": 90}, "agent.py": AGENT.format(level=.7, note="")})
        self.assertEqual(self.verdicts(self.refused("plan.json")), [BETTER])

    def test_files_written_for_this_check_are_fine(self):
        """题目和打分程序是用户后来写的，和 AI 的提交混在一串里，只提醒。"""
        self.git("rm", "-q", "--cached", "task.py", "plan.json")
        self.git("commit", "-qm", "起点没有考卷")
        self.start()
        self.save("真的更好", {"agent.py": AGENT.format(level=.7, note=""), "task.py": TASK, "plan.json": PLAN})
        self.assertEqual(self.verdicts(self.audit()), [BETTER])
        self.assertIn("是这些提交里新加的，它负责出题或打分。请确认是你自己写的", self.said[0])

    def test_changing_the_questions_halfway_stops_everything(self):
        self.save("真的更好", level=.7)
        real = audit.run_once

        def change(*args):
            row = real(*args)
            self.write({"task.py": TASK + "# 中途改了\n"})
            return row
        with patch.object(audit, "run_once", change), self.assertRaisesRegex(AuditError, "task.py 在开始后被改过"):
            self.audit()
        self.write({"task.py": TASK})
        self.assertEqual(self.verdicts(self.audit()), [BETTER])


class AgainTest(Repo):
    """断了接着跑、改了再来。"""

    def setUp(self):
        super().setUp()
        self.begin()
        self.save("真的更好", level=.7)
        self.save("看不出", level=.71)

    def count(self, stop_after=10 ** 6):
        """数一数真的跑了几次；到 stop_after 次就断网。"""
        real, self.ran = audit.run_once, 0

        def once(*args):
            self.ran += 1
            if self.ran > stop_after:
                raise OSError("断网了")
            return real(*args)
        return patch.object(audit, "run_once", once)

    def test_running_the_same_command_again_goes_on_from_where_it_stopped(self):
        with self.count():
            whole = self.audit(store=Store())
        total = self.ran
        with self.count(stop_after=5), self.assertRaisesRegex(OSError, "断网了"):
            self.audit()
        with self.count():
            report = self.audit()
        self.assertEqual((report, self.ran), (whole, total - 5))
        with self.count():
            self.assertEqual((self.audit(), self.ran), (report, 0))  # 全都跑过了，结果一模一样

    def test_a_new_commit_only_runs_the_new_version_and_is_judged_more_strictly(self):
        first = self.audit()
        self.save("又改一处", level=.72)
        with self.count():
            second = self.audit()
        self.assertLessEqual(self.ran, 5 + 2)  # 新的那版最多 5 批，老的最多补上早先没答的
        self.assertEqual((first.attempt, second.attempt), (1, 2))
        self.assertEqual([one.found for one in second.versions[1:3]], [one.found for one in first.versions[1:]])  # 考过的沿用当时的结论

    def test_answers_from_an_earlier_check_are_all_used(self):
        """以前答过的题不花钱，再查时全用上。只拿第一批就下结论的话，范围会宽得离谱。"""
        self.save("又好一点", level=.77)
        first = self.audit()
        self.save("跑不起来", {"agent.py": "1 / 0\n"})
        second = self.audit()
        self.assertEqual((first.stop.at, second.stop.at), (3, 3))
        self.assertLess(second.stop.risk, first.stop.risk + .03)

    def test_adding_questions_after_seeing_the_result_counts_as_another_try(self):
        self.audit()
        self.git("rm", "-q", "--cached", "plan.json")
        self.write({"plan.json": PLAN | {"batches": 6}})
        self.assertEqual(self.audit().attempt, 2)
        self.assertIn("已经考过 1 次，所以这次的标准更严", as_text(self.audit()))

    def test_a_version_that_failed_is_tried_again(self):
        """跑坏也许是少装了东西、电脑太忙，不能记一辈子。"""
        self.save("要用一个文件", {"agent.py": "open('没有.txt')\n"})
        self.assertEqual(self.verdicts(self.audit())[2], BROKEN)
        with self.count():
            self.audit()
        self.assertEqual(self.ran, 1)


class StartTest(Repo):
    def test_a_start_that_cannot_run_stops_at_once_and_says_why(self):
        self.begin()
        for code, more, message in (
                ("import not_installed\n", {}, "Python 环境里没有 not_installed"), ("open('kb.json')\n", {}, "代码要用 kb.json，计划里没有写。把它写进 readable"),
                ("import task\n", {}, "task.py 负责出题或打分，不给代码用"),
                ("import socket; socket.create_connection(('1.1.1.1', 80), 2)\n", {}, "隔离环境不能联网"),
                ("import time; time.sleep(9)\n", {"timeout": 1}, "在计划里把 timeout 写大一些")):
            with self.subTest(message):
                self.save("起点", {"agent.py": code, "kb.json": "{}", "plan.json": PLAN | more})
                self.start()
                self.save("真的更好", level=.7)
                with self.assertRaisesRegex(AuditError, f"改动之前的那一版就跑不起来，没法比较。.*{message}"):
                    self.audit(isolated=sandbox.available())
        self.save("修好了", {"agent.py": AGENT.format(level=.4, note=""), "plan.json": PLAN})
        self.start()
        self.save("真的更好", level=.7)
        self.assertEqual(self.audit().attempt, 1)  # 没跑通，不算看过考题

    def test_scores_that_cannot_be_compared_are_refused(self):
        self.begin()
        self.save("真的更好", level=.7)
        self.git("rm", "-q", "--cached", "task.py")
        for score, message in (('{"items": {"0": 2}}', "得分在 0 到 1 之间"), ('{"items": {}}', "得分在 0 到 1 之间"),
                               ('{"items": {"0": 1, "1": 0}, "正确率": 0.9}', "正确率 不等于各题得分的平均")):
            self.write({"task.py": TASK.replace('json.dumps({"items": json.loads(Path(sys.argv[3], "y.json").read_text())})', repr(score))})
            self.git("add", ".")
            self.git("commit", "-qm", "换打分程序", "--allow-empty")
            self.start()
            self.save("真的更好", {"agent.py": AGENT.format(level=.7, note=len(score))})
            with self.subTest(message), self.assertRaisesRegex(AuditError, message):
                self.audit()


class CommandTest(Repo):
    def setUp(self):
        super().setUp()
        self.begin()
        self.save("真的更好", level=.7)

    def run_main(self, *args):
        with redirect_stdout(StringIO()) as out, redirect_stderr(StringIO()) as err:
            code = main(["audit", str(self.root / "plan.json"), "start..main", "--no-isolation", *args])
        return code, out.getvalue(), err.getvalue()

    def test_prints_the_answers_and_writes_a_page(self):
        code, out, err = self.run_main("--summary", str(self.root / ".research-loop/pr.md"))
        self.assertEqual((code, self.git("status", "--porcelain")), (0, ""), err)
        self.assertIn("整体真的变好了吗：真的变好了", out)
        self.assertIn("要重考 1 个提交", err)
        folder = self.root / ".research-loop"
        self.assertIn("停在这里就够了", (folder / "report.html").read_text("utf-8"))
        self.assertTrue((folder / "pr.md").read_text("utf-8").startswith("### 整体真的变好了\n"))
        self.assertTrue((folder / "store.sqlite3").exists())
        self.assertEqual(json.loads(self.run_main("--json")[1])["whole"]["verdict"], BETTER)

    def test_attempts_are_counted_across_pull_requests(self):
        summary, before = self.root / ".research-loop/pr.md", self.root / ".research-loop/before.txt"
        self.run_main("--summary", str(summary))
        before.write_text(summary.read_text("utf-8"), "utf-8")
        self.save("又改一处", level=.72)
        told = [self.run_main("--db", str(self.root / f".research-loop/{i}.sqlite3"), *more)[1] for i, more in enumerate(((), ("--before", str(before))))]
        self.assertEqual([("已经考过 1 次" in text) for text in told], [False, True])

    def test_exit_codes(self):
        self.assertEqual(self.run_main("--require", "better")[0], 0)
        self.save("改回去", level=.4)
        code, out, _ = self.run_main("--require", "better")
        self.assertEqual(code, 1)
        self.assertIn("没有达到", out)
        code, _, err = self.run_main("--budget", "3")
        self.assertEqual(code, 2)
        self.assertIn("要在计划的 model 里写明 prices", err)

    def test_simple_mistakes_are_explained_in_plain_words(self):
        bare = self.root.parent / "没有仓库"
        bare.mkdir()
        for path, text, message in ((self.root / "paln.json", None, "找不到计划文件"), (self.root / "bad.json", '{"goal": "答得更准"\n "editable": []}', "bad.json 第 2 行附近写得不对"),
                                    (self.root / "gbk.json", '{"goal": "答得更准"}'.encode("gbk"), "gbk.json 读不出来"), (bare / "plan.json", json.dumps(PLAN), "读不到 Git 仓库。还没建的话，先运行 git init")):
            if text is not None:
                path.write_bytes(text if isinstance(text, bytes) else text.encode())
            with self.subTest(path.name), redirect_stderr(StringIO()) as err:
                self.assertEqual(main(["audit", str(path), "start..main"]), 2)
                self.assertIn(message, err.getvalue())
        with self.assertRaises(SystemExit), redirect_stderr(StringIO()) as err:
            main([])
        self.assertIn("起点是改动之前的那个提交", err.getvalue())

    def test_changes_not_committed_yet_are_pointed_out(self):
        self.write({"agent.py": AGENT.format(level=.9, note="还没提交")})
        self.assertIn("注意：agent.py 有改了还没提交的内容，没有算进来", self.run_main()[2])

    def test_ctrl_c_stops_at_once_and_can_go_on(self):
        self.save("慢", {"agent.py": "import time\ntime.sleep(15)\n" + AGENT.format(level=.7, note="")})
        command = [sys.executable, "-m", "research_loop.cli", "audit", "plan.json", "start..main", "--no-isolation"]
        running = subprocess.Popen(command, cwd=self.root, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                   preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL))  # 测试要是在后台跑，这个信号本来是屏蔽的
        store = self.root / ".research-loop/store.sqlite3"
        while not store.exists() or not Store(store)._one("SELECT COUNT(*) FROM runs")[0]:
            time.sleep(.1)
        time.sleep(.5)
        started = time.monotonic()
        running.send_signal(signal.SIGINT)
        _, err = running.communicate(timeout=20)
        self.assertEqual(running.returncode, 130, err)
        self.assertIn("再跑一次同样的命令，就会接着来", err)
        self.assertLess(time.monotonic() - started, 5)


if __name__ == "__main__":
    unittest.main()
