"""按题算证据：两版代码答同样的题，中途可以随时看结果，得出错误结论的机会不会变大。

允许出错的机会分成两份：

- 一小份给中途查看，用下注式检验（Waudby-Smith 和 Ramdas，2024）。先假设真实差距是某个数，每道题押一点注：
  这个假设要是对的，本金就很难越滚越大；滚到一定倍数，就把它排除。差距大的改动，早早就能认出来。
- 一大份留到事先定好的题全部答完，再检验一次（McNemar 检验，带连续性修正）。只看一次，所以灵敏得多，小改进靠它认出来。

最后这一次只用于每道题非对即错的打分。得分带小数时，“多数题涨一点点、少数题彻底失败”这类改动会骗过它，
所以全部用下注式检验，会保守一些。

只适合“每道题各答各的”，比如智能体答题。训练模型时，一次训练会同时影响所有题，要按种子算。
"""

from __future__ import annotations

import math
from collections import Counter
from statistics import NormalDist

EARLY = 0.2  # 中途查看分到的份额
BETS = (0.8, 0.3, 0.1)  # 每次押本金的几成。大注很快认出大差距，小注才分得清小差距；本金平均分给三种押法


def bounds(diffs, alpha, done=False):
    """diffs 是每道题“新的减旧的”得分，在 -1 到 1 之间；done 表示事先定好的题已经全部答完。返回 (平均差距, 下限, 上限)。

    中途看几次、什么时候停都可以，漏掉真实差距的概率不超过 alpha。只有一个条件：总共答几道题要事先定好，不能看了结果再加。
    """
    count = Counter(diffs)
    if not count:
        return 0.0, -1.0, 1.0
    if min(count) < -1 or max(count) > 1:
        raise ValueError("每道题的分差要在 -1 到 1 之间")
    right_or_wrong = count.keys() <= {-1, 0, 1}
    share = alpha * EARLY if right_or_wrong else alpha
    low, high = _bet(count, share / 2), -_bet(Counter({-d: n for d, n in count.items()}), share / 2)
    if done and right_or_wrong:
        last_low, last_high = last_look(count, alpha - share)
        low, high = max(low, last_low), min(high, last_high)
    return _mean(count), low, high


def _mean(count):
    return sum(d * n for d, n in count.items()) / count.total()


def _bet(count, alpha):
    """押“真实差距比 guess 大”。赢到 1/alpha 倍的 guess 都被排除，返回还没被排除的最小值。"""
    goal = math.log(len(BETS) / alpha)

    def won(guess):  # 猜得越小越容易赢，所以可以用二分法找分界
        logs = [sum(n * math.log1p(bet * (d - guess) / (1 + guess)) for d, n in count.items()) for bet in BETS]
        top = max(logs)
        return top + math.log(sum(math.exp(x - top) for x in logs)) >= goal

    return -1.0 if not won(-1 + 1e-9) else _border(won, -1 + 1e-9, 1.0)


def last_look(count, alpha):
    """只看一次时的区间（Tango，1998，带连续性修正）：真实差距如果是 guess，看到现在这样的结果并不奇怪，就留在区间里。

    guess 是 0 时就是 McNemar 检验，所以区间不含 0 和检验显著是一回事。
    """
    n, z = count.total(), NormalDist().inv_cdf(1 - alpha / 2)

    def odd(guess):
        up, down, gap = (count[1], count[-1], guess) if guess >= 0 else (count[-1], count[1], -guess)
        part = up + down - gap * (2 * n - up + down)  # 差距固定时，最符合数据的“反方向变化”比例
        back = (part + math.sqrt(part * part + 8 * n * down * gap * (1 - gap))) / (4 * n)
        far = max(abs(up - down - n * gap) - 1, 0)
        return far * far > z * z * n * (2 * back + gap * (1 - gap))

    center = _mean(count)
    return tuple(end if not odd(end) else _border(odd, end, center) for end in (-1.0, 1.0))


def _border(test, yes, no):
    """在 test 成立的 yes 和不成立的 no 之间，找到分界。"""
    for _ in range(40):
        middle = (yes + no) / 2
        yes, no = (middle, no) if test(middle) else (yes, middle)
    return yes


def hopeless(diffs, alpha, most, hope=1.5):
    """真实差距就算比目前看到的大一些（hope 倍标准误），答完事先定好的 most 道题也分不出好坏。提前放弃只会少下结论。

    取 1.5 倍时省下的题和少认出的改进，见 evaluation/ITEM_SIM.md。
    """
    count = Counter(diffs)
    n, center = count.total(), _mean(count)
    slack = hope * math.sqrt(max(sum(d * d * k for d, k in count.items()) / n - center * center, 0) / n)
    _, low, high = bounds(Counter({d: k * most / n for d, k in count.items()}), alpha, done=True)
    return low + slack < 0 < high - slack
