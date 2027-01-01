"""三个问题怎么判。考场是假的，不起进程，所以很快。"""

import random
import unittest
from collections import Counter

from research_loop.judge import (
    BETTER,
    BROKEN,
    EACH,
    STOP,
    UNSURE,
    WHOLE,
    WORSE,
    Found,
    Stop,
    nearly,
    rate,
    stop,
    watch,
)


class Exam:
    """假的考场。levels 是每一版答对的把握，同一道题的运气对每一版都一样；bad 是 {版: 从第几批开始跑坏}。"""

    def __init__(self, *levels, batch=50, bad=None, seed=1):
        self.levels, self.batch, self.bad, self.seed, self.asked = levels, batch, bad or {}, seed, {}

    def ask(self, versions, batch):
        out = {}
        for version in versions:
            self.asked.setdefault(version, set()).add(batch)
            lucky = random.Random(f"{self.seed}-{batch}")
            level = self.levels[version]
            out[version] = "坏了" if batch >= self.bad.get(version, 99) else {
                f"{batch}-{i}": int(lucky.random() < (level(batch) if callable(level) else level)) for i in range(self.batch)}
        return out

    def have(self, version, batch):
        return batch in self.asked.get(version, ())

    def broken(self, version):
        return any(batch >= self.bad.get(version, 99) for batch in self.asked.get(version, ()))


class Steps(Exam):
    """每批 40 道题。写明每一步在每批里让几道题变对、几道题变错。"""

    def __init__(self, *steps):
        super().__init__(*[0] * (len(steps) + 1))
        self.steps = steps

    def ask(self, versions, batch):
        out = {}
        for version in versions:
            self.asked.setdefault(version, set()).add(batch)
            right = {i: int(i < 20) for i in range(40)}
            for step in self.steps[:version]:
                up, down = step(batch)
                for i in [i for i in right if not right[i]][:up] + [i for i in right if right[i]][:down]:
                    right[i] = 1 - right[i]
            out[version] = right
        return out


def verdicts(exam, *pairs, batches=16, alpha=.01):
    return [one.verdict for one in watch(exam, dict.fromkeys(pairs, alpha), batches).values()]


class WatchTest(unittest.TestCase):
    def test_says_better_worse_or_cannot_tell(self):
        exam = Exam(.4, .7, .7, .5)
        found = watch(exam, {(0, 1): .01, (1, 2): .01, (2, 3): .01}, 16)
        self.assertEqual([one.verdict for one in found.values()], [BETTER, UNSURE, WORSE])
        self.assertEqual((found[1, 2].changed, found[1, 2].diff), (0, 0))
        self.assertTrue(all(one.low <= one.diff <= one.high for one in found.values()))
        self.assertLess(max(map(len, exam.asked.values())), 16)  # 都有结论了就不再加题

    def test_answers_paid_for_by_other_comparisons_can_change_an_early_no(self):
        """第 1 版前 8 批看不出，后来才显出差别。第 2 版要做到最后才能下结论，第 1 版陪着答，也就认出来了。"""
        def late(batch):
            return (1, 1) if batch < 8 else (6, 0)
        alone = Steps(late)
        self.assertEqual((verdicts(alone, (0, 1), batches=12, alpha=.05 / 3), len(alone.asked[1]) < 12), ([UNSURE], True))
        together = verdicts(Steps(late, lambda batch: (2, 1)), (0, 1), (1, 2), (0, 2), batches=12, alpha=.05 / 3)
        self.assertEqual(together, [BETTER, UNSURE, BETTER])

    def test_the_most_important_comparison_uses_every_question(self):
        """整体到底好了多少，范围要窄才有用，所以早有了结论也答到最后；别的比较白得的题，也让范围更窄。"""
        exam, pairs = Exam(.4, .7, .7), {(0, 1): .01, (1, 2): .01, (0, 2): .01}
        early = watch(exam, pairs, 16)
        exam.asked.clear()
        first = watch(exam, pairs, 16, whole=(0, 2))
        asked = {version: len(batches) for version, batches in exam.asked.items()}
        self.assertEqual((asked[0], asked[2]), (16, 16))
        self.assertLess(first[0, 2].high - first[0, 2].low, .7 * (early[0, 2].high - early[0, 2].low))
        again = watch(exam, pairs, 16, free=True)
        self.assertEqual({version: len(batches) for version, batches in exam.asked.items()}, asked)  # 没有多答一道
        self.assertTrue(all(again[pair].items == 50 * min(asked[version] for version in pair) for pair in pairs))

    def test_a_version_that_breaks_later_is_broken_however_good_it_looked(self):
        told = []
        found = watch(Exam(.3, .7, .72, bad={1: 5}), {(0, 1): .01, (1, 2): .01}, 16, lambda pair, one: told.append((pair, one.verdict)))
        self.assertEqual(found[0, 1].verdict, BETTER)  # 早就有了结论，没再答到出错的那一批
        found = watch(Exam(.5, .5, .52, bad={1: 2}), {(0, 1): .01, (1, 2): .01}, 16)
        self.assertEqual((found[0, 1].verdict, found[0, 1].error), (BROKEN, "坏了"))
        self.assertEqual((found[1, 2].verdict, found[1, 2].error), (UNSURE, "比到一半，前一版跑坏了：坏了"))  # 不怪后面那一版
        self.assertIn(((0, 1), BETTER), told)

    def test_versions_must_answer_the_same_questions(self):
        exam = Exam(.5, .5)
        real = exam.ask
        exam.ask = lambda versions, batch: real(versions, batch) | {1: {"别的题": 1}}
        with self.assertRaisesRegex(ValueError, "答的题不一样"):
            verdicts(exam, (0, 1))


class StopTest(unittest.TestCase):
    def stop(self, *levels, batches=16, **more):
        return stop(Exam(*levels, **more), len(levels) - 1, batches, .03, .01)

    def test_stops_at_the_earliest_version_that_is_good_enough(self):
        found = self.stop(.4, .7, .7, .7, batch=100)
        self.assertEqual((found.at, found.gap), (1, 0))
        self.assertLess(found.most, .03)
        self.assertGreater(found.risk, .2)  # 再往前就是改动之前的，差得多
        self.assertTrue(found.sure)

    def test_a_bad_version_in_the_middle_is_not_in_the_way(self):
        self.assertEqual(self.stop(.4, .7, .5, .7, batch=100).at, 1)

    def test_a_later_version_that_is_much_better_is_not_given_up(self):
        """最后一版又变差了。第 0 版和它差不多，可是中间那一版好得多，不能劝用户退回第 0 版。"""
        self.assertEqual(self.stop(.5, .8, .5, batch=100).at, 1)

    def test_too_few_questions_means_staying_at_the_last_version(self):
        found = self.stop(.5, .53, .55, batch=20, batches=5)
        self.assertEqual((found.at, found.most, found.sure), (2, 0, False))

    def test_nothing_helped(self):
        self.assertEqual(self.stop(.6, .6, .6, batch=100).at, 0)

    def test_broken_versions_are_skipped(self):
        self.assertEqual(self.stop(.4, .7, .7, batch=100, bad={1: 0}).at, 2)
        self.assertEqual(self.stop(.4, .7, .9, batch=100, bad={2: 0}).at, 1)
        self.assertEqual(self.stop(.4, .7, .7, batch=100, bad={2: 0, 1: 0}), Stop(0))
        self.assertEqual(self.stop(.4, .7, .7, .7, batch=100, bad={1: 2}).at, 2)  # 做到一半才跑坏

    def test_answers_already_there_are_used_first(self):
        exam = Exam(.4, .7, .7, batch=100)
        watch(exam, {(0, 1): .01, (1, 2): .01, (0, 2): .01}, 16)
        before = {version: len(batches) for version, batches in exam.asked.items()}
        stop(exam, 2, 16, .03, .01)
        self.assertEqual(len(exam.asked[0]), before[0])  # 第 0 版差得多，不用再答

    def test_no_worse_needs_more_questions_than_a_quick_look(self):
        self.assertGreater(nearly(Exam(.6, .6, batch=100), 1, [0], 16, .03, .005)[0], -.03)
        self.assertLess(nearly(Exam(.6, .6, batch=20), 1, [0], 5, .03, .005)[0], -.03)
        self.assertLess(nearly(Exam(.6, .5, batch=100), 1, [0], 16, .03, .005)[0], -.03)


class GuaranteeTest(unittest.TestCase):
    def test_shares_add_up(self):
        self.assertAlmostEqual(WHOLE + EACH + STOP, 1)
        self.assertEqual(rate(1), .05)
        self.assertLessEqual(sum(map(rate, range(2, 2000))), .05)

    def test_a_whole_report_is_wrong_less_often_than_promised(self):
        """4 版其实一样好，再来一版差 8 点。一份报告里只要有一处说错，就算错。答对的运气每一版各算各的，这样最容易误报。"""
        levels, wrong, runs = (.5, .5, .5, .42, .5), Counter(), 150

        class Noisy(Exam):
            def ask(self, versions, batch):
                out = {}
                for v in versions:
                    self.asked.setdefault(v, set()).add(batch)
                    luck = random.Random(f"{self.seed}-{batch}-{v}")
                    out[v] = {i: int(luck.random() < self.levels[v]) for i in range(self.batch)}
                return out
        for seed in range(runs):
            exam, alpha = Noisy(*levels, batch=40, seed=seed), rate(1)
            pairs = {(i, i + 1): alpha * EACH / 4 for i in range(4)} | {(0, 4): alpha * WHOLE}
            found = watch(exam, pairs, 12)
            bad = any(not one.low <= levels[new] - levels[old] <= one.high for (old, new), one in found.items())
            end = stop(exam, 4, 12, .03, alpha * STOP)
            bad |= max(levels[end.at:]) - levels[end.at] > max(end.most, 0) + 1e-9 and end.at < 4
            wrong[bool(bad)] += 1
        self.assertLessEqual(wrong[True] / runs, .05)


class FoundTest(unittest.TestCase):
    def test_starts_without_a_conclusion(self):
        self.assertEqual((Found().verdict, Found().low, Found().high), ("", -1, 1))


if __name__ == "__main__":
    unittest.main()
