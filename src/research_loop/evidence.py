"""按题算证据：两版代码答同样的题，随时可以看结果、随时可以停，得出错误结论的机会都不变大。

用的是下注式检验（Waudby-Smith 和 Ramdas，2024）。先假设真实差距是某个数，每道题押一点注：
这个假设要是对的，本金就很难越滚越大；滚到 1/alpha 倍，就把它排除。剩下没被排除的数就是区间。

只适合“每道题各答各的”，比如智能体答题。训练模型时，一次训练会同时影响所有题，要按种子算。
"""

from __future__ import annotations

import math
from collections import Counter

BETS = (0.8, 0.3, 0.1)  # 每次押本金的几成。大注很快认出大差距，小注才分得清小差距；本金平均分给三种押法


def bounds(diffs, alpha):
    """diffs 是每道题“新的减旧的”得分，在 -1 到 1 之间。返回 (平均差距, 下限, 上限)。

    不管中途看过几次、什么时候停，区间漏掉真实差距的概率都不超过 alpha。
    """
    count = Counter(diffs)
    if not count:
        return 0.0, -1.0, 1.0
    if min(count) < -1 or max(count) > 1:
        raise ValueError("每道题的分差要在 -1 到 1 之间")
    center = sum(d * n for d, n in count.items()) / count.total()
    return center, _lower(count, alpha / 2), -_lower(Counter({-d: n for d, n in count.items()}), alpha / 2)


def _lower(count, alpha):
    """押“真实差距比 guess 大”。赢到 1/alpha 倍的 guess 都被排除，返回还没被排除的最小值。"""
    goal = math.log(len(BETS) / alpha)

    def won(guess):  # 猜得越小越容易赢，所以可以用二分法找分界
        logs = [sum(n * math.log1p(bet * (d - guess) / (1 + guess)) for d, n in count.items()) for bet in BETS]
        top = max(logs)
        return top + math.log(sum(math.exp(x - top) for x in logs)) >= goal

    low, high = -1 + 1e-9, 1.0
    if not won(low):
        return -1.0
    for _ in range(40):
        middle = (low + high) / 2
        low, high = (middle, high) if won(middle) else (low, middle)
    return low


def hopeless(diffs, alpha, most, hope=1.5):
    """真实差距就算比目前看到的大一些（hope 倍标准误），用完 most 道题也分不出好坏。提前放弃只会少下结论。

    取 1.5 倍时，没用的改动平均少做六成的题，真改进只少找到约 2 个百分点，见 evaluation/ITEM_SIM.md。
    """
    n, count = len(diffs), Counter(diffs)
    center = sum(diffs) / n
    slack = hope * math.sqrt(max(sum(d * d for d in diffs) / n - center * center, 0) / n)
    later = Counter({d: k * most / n for d, k in count.items()})
    low, high = _lower(later, alpha / 2), -_lower(Counter({-d: k for d, k in later.items()}), alpha / 2)
    return low + slack < 0 < high - slack
