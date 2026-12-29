import json
import random
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from research_loop.campaign import Stage
from research_loop.check import HOLDS, REFUTED, UNCLEAR, judge
from research_loop.journal import Journal
from research_loop.study import (
    WAITING,
    StudyError,
    decide,
    latest,
    load_plan,
    overview,
    run,
    schedule,
    text_problems,
)

# GAP 是 new 的优势；CRASH 里的种子会让 new 崩溃；每次运行都记一行，用来数跑了几次。
SCRIPT = """
import json, random, sys
method, seed = sys.argv[1], int(sys.argv[2])
open("calls.txt", "a").write(f"{method} {seed}\\n")
settings = json.load(open("settings.json"))
if method == "new" and seed in settings.get("crash", []):
    sys.exit("内存不够")
score = random.Random(f"{method}{seed}").gauss(0, 1) + (settings["gap"] if method == "new" else 0)
print("训练日志")
print(json.dumps({"score": 1.0 if settings.get("fixed") else score}))
"""


class StudyTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        (self.root / "train.py").write_text(SCRIPT, encoding="utf-8")
        self.journal = Journal(self.root / "db.sqlite3")

    def plan(self, gap=0.0, **changes):
        settings = {k: changes.pop(k) for k in ("crash", "fixed") if k in changes}
        (self.root / "settings.json").write_text(json.dumps({"gap": gap} | settings))
        plan = {"question": "new 更好吗", "claim": "new > base", "metric": "score", "max_seeds": 10,
                "command": [sys.executable, "train.py", "{method}", "{seed}"]} | changes
        (self.root / "plan.json").write_text(json.dumps(plan))
        return load_plan(self.root / "plan.json")

    def calls(self):
        return (self.root / "calls.txt").read_text().split("\n")[:-1]

    def test_clear_gap_stops_early_and_waits_for_a_person(self):
        study = run(self.journal, self.plan(gap=8))
        view = overview(self.journal, study)
        self.assertEqual((view["status"], view["conclusion"]["verdict"], len(view["runs"])), (WAITING, HOLDS, 10))
        self.assertEqual(view["conclusion"]["report"]["level"], 97.5)
        decide(self.journal, study, "张三", True, "和预期一致")
        self.assertEqual(overview(self.journal, study)["status"], "采用")
        with self.assertRaises(StudyError):
            decide(self.journal, study, "张三", False, "反悔")

    def test_no_gap_runs_to_the_end(self):
        view = overview(self.journal, run(self.journal, self.plan()))
        self.assertEqual([look["seeds"] for look in view["looks"]], [5, 10])
        self.assertIn(view["conclusion"]["verdict"], (UNCLEAR, REFUTED))

    def test_plan_is_registered_before_any_run(self):
        study = run(self.journal, self.plan(gap=8))
        stages = [r["stage"] for r in self.journal.list_artifacts(study)]
        self.assertEqual(stages[:3], [Stage.QUESTION, Stage.EXPERIMENT_SPEC, Stage.EXECUTION])

    def test_failed_runs_are_kept_and_disclosed(self):
        view = overview(self.journal, run(self.journal, self.plan(gap=8, crash=[1])))
        self.assertEqual(view["failed"], 1)
        self.assertIn("内存不够", next(r["row"]["error"] for r in view["runs"] if r["row"]["status"] == "failed"))
        self.assertNotEqual(view["looks"][0]["verdict"], HOLDS)
        self.assertIn("失败", view["conclusion"]["text"])

    def test_broken_setup_stops_without_a_conclusion(self):
        for changes, word in (({"crash": list(range(20))}, "内存不够"), ({"fixed": True}, "种子")):
            with self.subTest(word):
                study = run(self.journal, self.plan(**changes))
                view = overview(self.journal, study)
                self.assertEqual((view["status"], len(view["runs"])), ("没有继续", 10))
                self.assertIn(word, view["conclusion"]["text"])
                with self.assertRaises(StudyError):
                    decide(self.journal, study, "张三", True, "照样采用")

    def test_resume_does_not_repeat_runs(self):
        seen = []

        def stop(text):
            seen.append(text)
            if len(seen) == 4:
                raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            run(self.journal, self.plan(gap=8), tell=stop)
        study = self.journal.list_campaigns()[0]["id"]
        self.assertEqual(overview(self.journal, study)["status"], "没有跑完")
        run(self.journal, study_id=study)
        self.assertEqual(len(self.calls()), len(set(self.calls())))
        self.assertEqual(overview(self.journal, study)["status"], WAITING)
        with self.assertRaises(StudyError):
            run(self.journal, study_id=study)

    def test_wrong_text_is_rewritten_then_replaced(self):
        def exaggerate(plan, known, problems, on_call):
            return {"verdict": HOLDS, "text": "new 比 base 高 99.99，非常显著。"}
        view = overview(self.journal, run(self.journal, self.plan(gap=8), write_with=exaggerate))
        self.assertEqual((len(view["drafts"]), view["conclusion"]["author"]), (3, "rules"))

        def offline(*args):
            raise OSError("断网")
        view = overview(self.journal, run(self.journal, self.plan(gap=8), write_with=offline))
        self.assertEqual((view["status"], view["conclusion"]["author"]), (WAITING, "rules"))

    def test_text_rules(self):
        study = run(self.journal, self.plan(gap=0))
        end = latest(self.journal.list_artifacts(study))
        known = {"结论": UNCLEAR, "更好的方法": "v2", "对比方法": "v1", "指标": "f1", "失败的运行数": 2,
                 "平均优势": 0.01234, "置信水平百分数": 98.75}
        good = "证据不足以说明 v2 的 f1 更高，平均优势 0.012（1.2 个百分点），98.75% 区间包含零，2 次运行失败。"
        self.assertEqual(text_problems({"verdict": UNCLEAR, "text": good}, known), [])
        for text, word in ((good.replace("0.012", "0.013"), "0.013"), (good.replace("98.75", "95"), "数字 95 "),
                           ("v2 的 f1 更高，2 次运行失败。", "证据不足"), (good.replace("失败", "异常"), "失败")):
            with self.subTest(word):
                self.assertIn(word, "".join(text_problems({"verdict": UNCLEAR, "text": text}, known)))
        self.assertTrue(text_problems({"verdict": HOLDS, "text": good}, known))
        span = known | {"区间下限": -0.0077, "区间上限": 0.0263}
        for text, bad in (("区间 -0.77 至 2.63 个百分点", 0), ("区间 [-0.77, 2.63]%", 0), ("区间 0.78 至 2.63 个百分点", 1),
                          ("区间 0.77 至 2.63", 2)):
            with self.subTest(text):
                found = text_problems({"verdict": UNCLEAR, "text": good + text}, span)
                self.assertEqual(len(found), bad, found)
        self.assertTrue(end["text"])

    def test_bad_plans(self):
        for changes in ({"claim": "new"}, {"command": "python train.py"}, {"command": ["python", "{seed}"]},
                        {"first_seeds": 2}, {"max_seeds": 4}, {"metric": ""}, {"typo": 1}):
            with self.subTest(changes), self.assertRaises(StudyError):
                self.plan(**changes)

    def test_looking_more_often_does_not_inflate_false_claims(self):
        rng, points, wrong = random.Random(0), schedule({"first_seeds": 5, "max_seeds": 30}), 0
        for _ in range(800):
            a, b = ([rng.gauss(0, 1) for _ in range(30)] for _ in range(2))
            wrong += next((v == HOLDS for n in points
                           if (v := judge(a[:n], b[:n], True, len(points))[0]) != UNCLEAR), False)
        self.assertLess(wrong / 800, 0.04)


if __name__ == "__main__":
    unittest.main()
