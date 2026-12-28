import random
import unittest

from research_loop.evidence import bounds, hopeless


class EvidenceTest(unittest.TestCase):
    def test_looking_after_every_batch_does_not_raise_the_error_rate(self):
        rng, missed = random.Random(1), 0
        for _ in range(300):
            diffs, wrong = [], False
            for _ in range(15):  # 每加 40 道题看一次；真实差距是 0.1
                diffs += rng.choices((1, -1, 0), (.2, .1, .7), k=40)
                _, low, high = bounds(diffs, 0.05)
                wrong |= not low <= 0.1 <= high
            missed += wrong
        self.assertLess(missed / 300, 0.05)

    def test_finds_real_differences_in_both_directions(self):
        better = [1] * 60 + [-1] * 20 + [0] * 220
        center, low, high = bounds(better, 0.05)
        self.assertAlmostEqual(center, 40 / 300)
        self.assertTrue(0 < low < center < high)
        self.assertEqual(bounds([-d for d in better], 0.05), (-center, -high, -low))

    def test_no_evidence_no_conclusion(self):
        self.assertEqual(bounds([], 0.05), (0.0, -1.0, 1.0))
        center, low, high = bounds([0] * 80, 0.05)  # 一模一样也只能说差距不大
        self.assertEqual(center, 0)
        self.assertTrue(low < 0 < high)
        with self.assertRaises(ValueError):
            bounds([2], 0.05)

    def test_stricter_level_gives_wider_interval(self):
        diffs = [1] * 30 + [-1] * 10 + [0] * 160
        self.assertLess(bounds(diffs, 0.01)[1], bounds(diffs, 0.05)[1])

    def test_partial_scores_work(self):
        _, low, high = bounds([0.5, 0.25, 0, -0.25] * 100, 0.05)
        self.assertTrue(low < 0.125 < high)

    def test_gives_up_only_when_there_is_no_hope(self):
        self.assertTrue(hopeless([1] * 11 + [-1] * 10 + [0] * 99, 0.01, 480))
        self.assertFalse(hopeless([1] * 18 + [-1] * 6 + [0] * 96, 0.01, 480))


if __name__ == "__main__":
    unittest.main()
