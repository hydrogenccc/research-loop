import json
import random
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from research_loop.check import (
    HOLDS,
    REFUTED,
    UNCLEAR,
    CheckError,
    check,
    interval,
    judge,
    t_quantile,
)


class CheckTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def write(self, a, b, extra="", name="runs.csv"):
        lines = ["method,seed,acc,status"]
        for method, values in (("new", a), ("base", b)):
            lines += [f"{method},{i},{'' if v is None else v},{'failed' if v is None else 'ok'}"
                      for i, v in enumerate(values)]
        (self.root / name).write_text("\n".join(lines) + "\n" + extra, encoding="utf-8")

    def verdict(self, **options):
        return check(self.root, "new > base", "acc", **options)

    def test_t_quantile_matches_tables(self):
        for df, expected in ((2, 4.3027), (4, 2.7764), (9, 2.2622), (30, 2.0423)):
            self.assertAlmostEqual(t_quantile(0.975, df), expected, places=3)

    def test_welch_interval_matches_reference(self):
        # 手算：均值差 -2，标准误 sqrt(1/2 + 2)，自由度约 5.882。
        center, low, high = interval([1, 2, 3, 4, 5], [1, 3, 5, 7, 9], False)
        self.assertAlmostEqual(center, -2)
        self.assertAlmostEqual(low, -5.8877, places=2)
        self.assertAlmostEqual(high, 1.8877, places=2)

    def test_clear_gain_holds(self):
        self.write([.90, .91, .92, .90, .91], [.80, .82, .81, .80, .81])
        self.assertTrue(self.verdict().clean)

    def test_gain_within_seed_noise_is_unclear_and_suggests_seeds(self):
        self.write([.84, .79, .88, .81, .86], [.82, .83, .80, .84, .81])
        report = self.verdict()
        self.assertEqual(report.verdict, UNCLEAR)
        self.assertIn("种子", report.comparisons[0].next_steps[0])

    def test_opposite_direction_is_refuted(self):
        self.write([.80, .82, .81], [.90, .915, .92])
        self.assertEqual(self.verdict().verdict, REFUTED)
        self.assertEqual(self.verdict(lower_is_better=True).verdict, HOLDS)

    def test_too_few_runs(self):
        self.write([.95, .96], [.80, .81])
        self.assertEqual(self.verdict().verdict, UNCLEAR)

    def test_failed_run_can_overturn_a_win(self):
        self.write([.90, .91, .92, None, None], [.80, .82, .81, .80, .81])
        result = self.verdict().comparisons[0]
        self.assertEqual(result.verdict, UNCLEAR)
        self.assertIn("失败", result.reason)
        self.assertIn("runs.csv:5", result.notes[0])

    def test_repeated_seed_is_disclosed(self):
        self.write([.90, .91, .92, .90], [.80, .82, .81, .80], "new,0,0.70,ok\n")
        result = self.verdict().comparisons[0]
        self.assertEqual(result.verdict, UNCLEAR)
        self.assertTrue(any("不止一次" in note for note in result.notes))

    def test_seed_without_effect(self):
        self.write([.9, .9, .9], [.80, .82, .81])
        self.assertIn("完全一样", self.verdict().comparisons[0].reason)

    def test_reported_best_run(self):
        self.write([.90, .91, .95, .90], [.80, .82, .81, .80])
        report = self.verdict(reported={"new": "0.95", "base": "0.81"})
        self.assertEqual(len(report.problems), 1)
        self.assertIn("最好的一次", report.problems[0])
        self.assertFalse(report.clean)

    def test_json_files_and_datasets(self):
        for name, gap in (("x", .1), ("y", -.1)):
            for seed in range(3):
                for method, value in (("new", .8 + gap), ("base", .8)):
                    (self.root / f"{name}-{seed}-{method}.json").write_text(json.dumps({
                        "config": {"method": method, "seed": seed, "dataset": name},
                        "metrics": {"acc": value + seed / 100 * (1 + (method == "new"))}}))
        report = self.verdict()
        self.assertEqual([c.verdict for c in report.comparisons], [REFUTED, HOLDS])
        self.assertIn("1 个不成立，1 个成立", report.summary)
        self.assertEqual(report.verdict, REFUTED)
        self.assertEqual(self.verdict(dataset="x").verdict, HOLDS)

    def test_wrong_metric_lists_choices(self):
        self.write([.9], [.8])
        with self.assertRaisesRegex(CheckError, "acc"):
            check(self.root, "new > base", "f1")

    def write_configs(self, a_config, b_config, header="epochs"):
        lines = [f"method,seed,acc,{header}"]
        for method, base, configs in (("new", .9, a_config), ("base", .8, b_config)):
            lines += [f"{method},{s},{base + s / 100 + i / 50:.3f},{c}"
                      for s in range(4) for i, c in enumerate(configs)]
        (self.root / "runs.csv").write_text("\n".join(lines))

    def test_mixed_configs_are_refused_until_one_is_chosen(self):
        self.write_configs(["0.2", "0.5"], ["0.2", "0.5"], header="rate")
        with self.assertRaisesRegex(CheckError, "--where rate=0.2"):
            self.verdict()
        report = self.verdict(where={"rate": "0.50"})
        self.assertEqual(report.comparisons[0].n_a, 4)
        self.assertFalse(any("不止一次" in n for n in report.comparisons[0].notes))
        with self.assertRaisesRegex(CheckError, "0.2、0.5"):
            self.verdict(where={"rate": "9"})

    def test_unequal_budget_is_a_problem_but_equal_budget_is_not(self):
        self.write_configs(["100"], ["50"])
        self.assertIn("epochs", self.verdict().problems[0])
        self.write_configs(["100"], ["100.0"])
        self.assertEqual(self.verdict().problems, [])

    def test_exported_table_with_other_column_names(self):
        rows = [f"run-{m}-{s},{'crashed' if (m, s) == ('new', 3) else 'finished'},{m},{s},{v + s / 100}"
                for m, v in (("new", .9), ("base", .8)) for s in range(4)]
        (self.root / "wandb.csv").write_text("\n".join(["Name,State,algo,Seed,acc", *rows]))
        with self.assertRaisesRegex(CheckError, "没有方法 new"):
            self.verdict()
        report = self.verdict(columns={"method": "algo"})
        self.assertEqual((report.comparisons[0].n_a, report.comparisons[0].n_b), (3, 3))
        self.assertIn("crashed", report.comparisons[0].notes[0])

    def test_logs_reveal_runs_missing_from_the_table(self):
        self.write([.90, .91, .92], [.80, .82, .81])
        logs = self.root / "logs"
        logs.mkdir()
        for seed in range(3):
            (logs / f"new_seed{seed}.log").write_text("done")
            (logs / f"job{seed}.out").write_text(f"model: base\nseed={seed}\n")
        self.assertTrue(self.verdict(logs=logs).clean)
        (logs / "new_seed7.log").write_text("acc 0.61")
        (logs / "new-seed-1-retry.log").write_text("acc 0.70")
        (logs / "notes.txt").write_text("todo")
        report = self.verdict(logs=logs)
        self.assertEqual(report.verdict, HOLDS)
        self.assertFalse(report.clean)
        self.assertIn("种子 7", report.problems[0])
        self.assertIn("种子 1 ", report.problems[1])
        self.assertIn("notes.txt", report.notes[-1])

    def test_logs_prefer_the_longer_method_name(self):
        rows = [f"{m},{s},{v + s / 100}" for m, v in (("new", .9), ("base", .8), ("new_v2", .7))
                for s in range(3)]
        (self.root / "runs.csv").write_text("\n".join(["method,seed,acc", *rows]))
        logs = self.root / "logs"
        logs.mkdir()
        for name in ("new", "base", "new_v2"):
            for seed in range(4 if name == "new_v2" else 3):
                (logs / f"{name}_seed{seed}.log").write_text("")
        self.assertEqual(self.verdict(logs=logs).problems, [])

    def test_false_alarm_rate_when_methods_are_equal(self):
        rng = random.Random(7)
        wins = sum(judge([rng.gauss(0, 1) for _ in range(5)], [rng.gauss(0, 1) for _ in range(5)],
                         paired)[0] == HOLDS for paired in (True, False) for _ in range(1000))
        self.assertLess(wins / 2000, 0.04)  # 理论值约 2.5%


if __name__ == "__main__":
    unittest.main()
