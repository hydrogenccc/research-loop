"""模拟：会不会误报，多少道题才够。真相是自己编的，所以判没判错数得清。不联网，约半分钟。结果写进 SIMULATE.md。

重跑：uv run --locked python evaluation/simulate.py
"""

import math
import random
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from itertools import accumulate, pairwise, product
from pathlib import Path
from statistics import NormalDist, mean

from research_loop.evidence import EARLY, bounds, last_look
from research_loop.judge import (
    BETTER,
    EACH,
    RATE,
    STOP,
    UNSURE,
    WHOLE,
    WORSE,
    stop,
    watch,
)

HERE, BATCHES, START, MARGIN = Path(__file__).parent, 16, .5, .03
FLIPS = .12  # 不管有没有用，一个改动总会让一些题碰巧变对、变错。这里两样各占 6%


class Chain:
    """一串提交在考场上的表现。gains 是每个提交真正让正确率涨多少。同一道题的运气对每一版都一样。"""

    def __init__(self, gains, questions, seed):
        rng, self.size, self.gains = random.Random(seed), questions // BATCHES, gains
        self.levels, self.rows = list(accumulate(gains, initial=START)), []
        for _ in range(questions):
            row = [rng.random() < START]
            for level, gain in zip(self.levels, gains):
                up, down = FLIPS / 2 + max(gain, 0), FLIPS / 2 + max(-gain, 0)
                row.append(row[-1] != (rng.random() < (down / level if row[-1] else up / (1 - level))))
            self.rows.append(row)
        self.asked = Counter()

    def ask(self, versions, batch):
        self.asked.update({version: 1 for version in versions if self.asked[version] <= batch})
        return {version: {i: int(self.rows[i][version]) for i in range(batch * self.size, (batch + 1) * self.size)} for version in versions}

    def have(self, version, batch):
        return batch < self.asked[version]

    def broken(self, version):
        return False


def check(job):
    """重考一串提交，数一数报告里说错了什么。和 audit.py 里的步骤一样。"""
    gains, questions, seed = job
    exam, last = Chain(gains, questions, seed), len(gains)
    pairs = {pair: RATE * EACH / last for pair in pairwise(range(last + 1))} | {(0, last): RATE * WHOLE}
    watch(exam, pairs, BATCHES, whole=(0, last))
    end = stop(exam, last, BATCHES, MARGIN, RATE * STOP)
    found = watch(exam, pairs, BATCHES, free=True)
    gap = {pair: exam.levels[pair[1]] - exam.levels[pair[0]] for pair in pairs}
    verdict = any(one.verdict == BETTER and gap[pair] <= 1e-9 or one.verdict == WORSE and gap[pair] >= -1e-9 for pair, one in found.items())
    ranges = any(not one.low - 1e-9 <= gap[pair] <= one.high + 1e-9 for pair, one in found.items())
    late = max(exam.levels[end.at:]) - exam.levels[end.at] > max(end.most, 0) + 1e-9
    return {"说错了好坏": verdict, "范围没包住真相": ranges, "停得太早，比后面差得比说的多": late, "上面任何一样": verdict or ranges or late,
            "答的题": sum(exam.asked.values()) / (BATCHES * (last + 1))}


def power(job):
    """一串 5 个提交，其中一个真的涨 gain。认不认得出它。"""
    gain, questions, seed = job
    return watch(Chain((gain,), questions, seed), {(0, 1): RATE * EACH / 5}, BATCHES)[0, 1].verdict == BETTER


def peeking(seed, looks=20, batch=40):
    """两版其实一样好，每加 40 道题看一次，看到显著就停。返回 (普通的做法误报没有, 这里的做法误报没有)。"""
    z, rng, count, naive, ours = NormalDist().inv_cdf(.975), random.Random(seed), Counter(), False, False
    for look in range(1, looks + 1):
        count.update(rng.choices((1, -1, 0), (.08, .08, .84), k=batch))
        total, center = count.total(), (count[1] - count[-1]) / count.total()
        naive |= abs(center) > z * math.sqrt(max((count[1] + count[-1]) / total - center ** 2, 0) / total)
        if look % 4 == 0 and not ours:  # 每次都看也一样，少算几次省时间
            _, low, high = bounds(count, .05, done=look == looks)
            ours = low > 0 or high < 0
    return naive, ours


def false_alarm(compared, most=1000):
    """两版一样好时，变了的题里变好变坏各一半。对每种“变了几道题”，算最后一次检验误报的概率占允许值的几成，取最大的。"""
    alpha, up, worst = RATE / compared * (1 - EARLY), 0, 0
    for changed in range(1, most + 1):
        while up <= changed and last_look(Counter({1: up, -1: changed - up}), alpha)[0] <= 0:
            up += 1
        term = math.exp(math.lgamma(changed + 1) - math.lgamma(up + 1) - math.lgamma(changed - up + 1) - changed * math.log(2)) if up <= changed else 0
        chance = 0
        for k in range(up, changed + 1):
            chance, term = chance + term, term * (changed - k) / (k + 1)
        worst = max(worst, chance / (alpha / 2))
    return worst


def missed(job):
    """把 n 道题所有可能的结果加起来，算最后一次检验的范围漏掉真相的概率占允许值的几成。返回最大的一种：(几成, 变好的占多少, 变坏的占多少)。"""
    n, compared = job
    alpha, logs = RATE / compared * (1 - EARLY), [math.lgamma(k + 1) for k in range(n + 1)]
    ends = {(up, down): last_look(Counter({1: up, -1: down, 0: n - up - down}), alpha) for up in range(n + 1) for down in range(n + 1 - up)}

    def share(better, worse):
        same, total = 1 - better - worse, 0
        for (up, down), (low, high) in ends.items():
            rest = n - up - down
            if not low - 1e-9 <= better - worse <= high + 1e-9 and not (up and not better or down and not worse or rest and same < 1e-9):
                total += math.exp(logs[n] - logs[up] - logs[down] - logs[rest] + sum(k * math.log(p) for k, p in ((up, better), (down, worse), (rest, same)) if k))
        return total / alpha
    rates = (0, 1 / n, 3 / n, 8 / n, .05, .1, .2, .3, .5, .7, .9)
    return max((share(a, b), a, b) for a, b in product(rates, rates) if a >= b and a + b <= 1 + 1e-9)


CHAINS = {"5 个提交都没有用": (0, 0, 0, 0, 0), "有好有坏：涨 8 个点、没用、跌 5 个点、没用、涨 4 个点": (.08, 0, -.05, 0, .04)}
GAINS, SIZES = (.02, .03, .05, .08, .12, .2), (100, 200, 400, 800, 1600, 3200)


def report(repeats=1000, tries=300):
    jobs = [(gains, 640, seed) for gains in CHAINS.values() for seed in range(repeats)]
    cells = list(product(GAINS, SIZES))
    with ProcessPoolExecutor() as pool:
        checked = list(pool.map(check, jobs, chunksize=20))
        found = list(pool.map(power, [(*cell, seed) for cell in cells for seed in range(tries)], chunksize=50))
        looked = list(pool.map(peeking, range(2000), chunksize=50))
        few, cases = (1, 3, 7, 15, 30), list(product((60, 120, 240), (1, 7, 20)))
        alarms, gaps = max(pool.map(false_alarm, few)), max(pool.map(missed, cases))
    seen = {cell: mean(found[i * tries:(i + 1) * tries]) for i, cell in enumerate(cells)}
    lines = ["# 模拟：会不会误报，多少道题才够", "",
             "由 `evaluation/simulate.py` 生成。真相是自己编的，所以判没判错数得清。每个提交不管有没有用，都会让 12% 的题碰巧翻转，一半变对、一半变错。", "",
             "## 一份报告说错的机会", "",
             f"一串 5 个提交，640 道题，从头到尾重考一遍，各 {repeats} 次。保证的是：一份报告里的判断和范围全都对的把握不低于 95%，也就是最后一行不超过 5%。", "",
             "| 报告里出现 | " + " | ".join(CHAINS) + " |", "|---|---|---|"]
    for name in ("说错了好坏", "范围没包住真相", "停得太早，比后面差得比说的多", "上面任何一样"):
        lines.append(f"| {name} | " + " | ".join(f"{mean(one[name] for one in checked[i * repeats:(i + 1) * repeats]):.1%}" for i in range(len(CHAINS))) + " |")
    lines += ["", "有了结论的比较不再接着答，平均只答了全部题的 " + " 和 ".join(f"{mean(one['答的题'] for one in checked[i * repeats:(i + 1) * repeats]):.0%}" for i in range(len(CHAINS))) + "。", "",
              "## 边考边看，为什么不会误报", "",
              "两版其实一样好，每加 40 道题就看一次，最多 800 道，看到显著就停：", "",
              "| 怎么看 | 误报的机会 |", "|---|---|", f"| 普通的 95% 区间 | {mean(naive for naive, _ in looked):.1%} |", f"| 这里的做法 | {mean(ours for _, ours in looked):.1%} |",
              "", "## 多少道题能认出多大的提升", "",
              f"5 个提交里有一个真的有用，认出它的机会（各 {tries} 次）：", "",
              "| 它让正确率涨 | " + " | ".join(f"{size} 道题" for size in SIZES) + " |", "|---" * (len(SIZES) + 1) + "|"]
    lines += [f"| {100 * gain:.0f} 个点 | " + " | ".join(f"{seen[gain, size]:.0%}" for size in SIZES) + " |" for gain in GAINS]
    top, better, worse = gaps
    lines += ["", f"命令开头说的“大约能认出几个点”，是有八成把握认出的：约等于 {calibrate(seen):.0f} 除以题数的平方根。", "",
              "## 最后一次检验，逐个核算", "", "不靠随机数，把所有可能的结果加起来算：", "",
              f"- 两版一样好时，误报的概率最多是允许值的 {alarms:.1%}。算了 1 到 1000 道题变了、{few[0]} 到 {few[-1]} 个比较的每一种。",
              f"- 范围漏掉真相的概率，最多是允许值的 {top:.0%}（{100 * better:.0f}% 的题变好、{100 * worse:.0f}% 的题变坏时）。"
              "算了 60、120、240 道题，1、7、20 个比较，变好和变坏的比例从 0 到 90%。",
              "- 这种算法只用于每道题非对即错的打分。得分带小数时，最后一次也是下注，误报的上限由数学证明保证，不用核算。", ""]
    return "\n".join(lines)


def calibrate(seen):
    """八成把握认出的提升乘以题数的平方根，各种题数下差不多是同一个数。"""
    found = []
    for size in SIZES:
        for (a, one), (b, two) in pairwise([(gain, seen[gain, size]) for gain in GAINS]):
            if one < .8 <= two:
                found.append(100 * (a + (b - a) * (.8 - one) / (two - one)) * math.sqrt(size))
    return mean(found)


if __name__ == "__main__":
    assert UNSURE  # 模拟里的“看不出”不算错
    text = report()
    (HERE / "SIMULATE.md").write_text(text, encoding="utf-8")
    print(text)
