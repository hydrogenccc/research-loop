import math
import random
import unittest
from collections import Counter
from types import SimpleNamespace

from research_loop.evidence import EARLY, bounds, hopeless, last_look
from research_loop.lab import BETTER, UNSURE
from research_loop.prove import watch


class EvidenceTest(unittest.TestCase):
    def test_looking_after_every_batch_does_not_raise_the_error_rate(self):
        rng, missed = random.Random(1), 0
        for _ in range(300):
            diffs, wrong = [], False
            for look in range(1, 16):  # 每加 40 道题看一次，最后一批答完再检验一次；真实差距是 0.1
                diffs += rng.choices((1, -1, 0), (.2, .1, .7), k=40)
                _, low, high = bounds(diffs, 0.05, done=look == 15)
                wrong |= not low <= 0.1 <= high
            missed += wrong
        self.assertLess(missed / 300, 0.05)

    def test_last_look_never_cries_wolf_more_often_than_allowed(self):
        """两版其实一样好时，变了的题里变好变坏各一半。逐个算出“看着显著”的结果一共占多大概率。"""
        for alpha in (.05, .05 / 7, .05 / 20):
            for changed in range(1, 241):
                fewest = next((up for up in range(changed // 2, changed + 1)
                               if last_look(Counter({1: up, -1: changed - up, 0: 240 - changed}), alpha)[0] > 0), None)
                if fewest is not None:
                    chance = sum(math.comb(changed, up) for up in range(fewest, changed + 1)) / 2 ** changed
                    self.assertLessEqual(chance, alpha / 2, (alpha, changed))

    def test_last_look_interval_covers_the_real_difference(self):
        """对几种真实情况，把 60 道题所有可能的结果加起来，算区间漏掉真实差距的概率。"""
        n, alpha = 60, .05 / 3
        ranges = {(up, down): last_look(Counter({1: up, -1: down, 0: n - up - down}), alpha)
                  for up in range(n + 1) for down in range(n + 1 - up)}
        for better, worse in ((0, 0), (.02, 0), (.1, .1), (.2, .05), (.5, .1), (.9, .1), (.02, .3)):
            missed = sum(math.comb(n, up) * math.comb(n - up, down) * better ** up * worse ** down * (1 - better - worse) ** (n - up - down)
                         for (up, down), (low, high) in ranges.items() if not low - 1e-9 <= better - worse <= high + 1e-9)
            self.assertLessEqual(missed, alpha, (better, worse))

    def test_last_look_finds_what_the_early_looks_cannot(self):
        diffs = [1] * 48 + [-1] * 20 + [0] * 412  # 480 道题，提升约 6 个百分点
        self.assertLess(bounds(diffs, .05 / 5)[1], 0)
        self.assertGreater(bounds(diffs, .05 / 5, done=True)[1], 0)

    def test_scores_with_decimals_are_not_fooled_by_failures_not_seen_yet(self):
        """98% 的题各涨 2 个百分点、2% 的题彻底失败，平均没有变化。碰巧一道失败的都没碰到时，不能说真有用。"""
        self.assertLess(bounds([.02] * 107, .05, done=True)[1], 0)
        rng, wrong = random.Random(3), 0
        for _ in range(400):
            diffs = [-1 if rng.random() < .02 else .02 / .98 for _ in range(107)]
            wrong += bounds(diffs, .05, done=True)[1] > 0
        self.assertLessEqual(wrong / 400, .025)  # 普通检验在这里会误报 11.5%

    def test_scores_with_decimals_also_gain_from_the_last_look(self):
        rng = random.Random(2)
        diffs = [rng.choices((1, .5, 0, -.5, -1), (.07, .07, .8, .03, .03))[0] for _ in range(480)]  # 提升约 6 个百分点
        self.assertLess(bounds(diffs, .05 / 5)[1], 0)
        center, low, high = bounds(diffs, .05 / 5, done=True)
        self.assertTrue(0 < low < center < high)
        _, low, high = bounds([0.5, 0.25, 0, -0.25] * 100, 0.05, done=True)
        self.assertTrue(low < 0.125 < high)

    def test_finds_real_differences_in_both_directions(self):
        better = [1] * 70 + [-1] * 20 + [0] * 210
        for diffs in (better, [d * .9 for d in better]):  # 非对即错，带小数
            for done in (False, True):
                center, low, high = bounds(diffs, 0.05, done)
                self.assertTrue(0 < low < center < high)
                for a, b in zip(bounds([-d for d in diffs], 0.05, done), (-center, -high, -low)):
                    self.assertAlmostEqual(a, b)

    def test_no_evidence_no_conclusion(self):
        self.assertEqual(bounds([], 0.05), (0.0, -1.0, 1.0))
        for done in (False, True):
            center, low, high = bounds([0] * 80, 0.05, done)  # 一模一样也只能说差距不大
            self.assertEqual(center, 0)
            self.assertTrue(low < 0 < high)
        with self.assertRaises(ValueError):
            bounds([2], 0.05)

    def test_stricter_level_gives_wider_interval(self):
        diffs = [1] * 30 + [-1] * 10 + [0] * 160
        for done in (False, True):
            self.assertLess(bounds(diffs, 0.01, done)[1], bounds(diffs, 0.05, done)[1])
        self.assertTrue(0 < EARLY < .5)  # 大份留给最后一次

    def test_gives_up_only_when_there_is_no_hope(self):
        self.assertTrue(hopeless([1] * 20 + [-1] * 20 + [0] * 200, 0.01, 480))
        self.assertTrue(hopeless(Counter({1: 20, -1: 20, 0: 200}), 0.01, 480))  # 直接给计数也一样
        self.assertFalse(hopeless([1] * 24 + [-1] * 14 + [0] * 202, 0.01, 480))
        self.assertTrue(hopeless([.5] * 20 + [-.5] * 20 + [0] * 200, 0.01, 480))
        self.assertFalse(hopeless([1] * 14 + [-1] * 24 + [0] * 202, 0.01, 480))  # 快要证实变差了，也值得做完


class WatchTest(unittest.TestCase):
    """每批 40 道题，最多 12 批。steps 写明每一步在每批里让几道题变对、几道题变错。"""

    def watch(self, steps, pairs):
        self.asked = Counter()

        def values(versions, split, batches):
            rows = []
            for version in versions:
                right = {i: int(i < 20) for i in range(40)}
                for step in steps[:version]:
                    up, down = step(batches[0])
                    for i in [i for i in right if not right[i]][:up] + [i for i in right if right[i]][:down]:
                        right[i] = 1 - right[i]
                self.asked[version] += 40
                rows.append([{"items": right}])
            return None, rows
        lab = SimpleNamespace(plan={"lower_is_better": False}, values=values)
        return watch(lab, list(range(len(steps) + 1)), pairs, range(12))

    def test_stops_when_there_is_no_hope(self):
        found = self.watch([lambda batch: (1, 1)], {"all": (0, 1)})
        self.assertEqual(found["all"]["verdict"], UNSURE)
        self.assertLess(self.asked[1], 480)

    def test_answers_paid_for_by_other_comparisons_can_change_an_early_no(self):
        late = lambda batch: (1, 1) if batch < 8 else (6, 0)  # 前 8 批看不出，后来才显出差别
        steady = lambda batch: (3, 1)  # 一直要做到最后才能下结论
        alone = self.watch([late], {"1": (0, 1)})
        self.assertEqual((alone["1"]["verdict"], self.asked[1] < 480), (UNSURE, True))
        found = self.watch([late, steady], {"all": (0, 2), "1": (0, 1), "2": (1, 2)})
        self.assertEqual({k: v["verdict"] for k, v in found.items()}, {"all": BETTER, "1": BETTER, "2": BETTER})
        self.assertEqual(found["2"]["looks"][-1]["items"], 480)


if __name__ == "__main__":
    unittest.main()
