"""判断的规则是怎么选出来的：把几种规则放到 17 组真实记录上比。只读记录，不联网，约半分钟。

agent_runs/ 里每一组是 AI 改出来的一串版本，每一版都答过同样的几百到一千道题。把这些题当成全部的真相，
每次有放回地抽几道当考题，照规则下判断，再回到真相里看判得对不对。结果写进 CHOICES.md。

重跑：uv run --locked python evaluation/choices.py
"""

import json
import random
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from functools import lru_cache
from pathlib import Path
from statistics import mean

from research_loop.commits import added_lines
from research_loop.evidence import EARLY, last_look
from research_loop.judge import EACH, RATE, STOP, WHOLE

HERE, MARGIN, REPEATS = Path(__file__).parent, .03, 200
SIZES = (320, 640, 960, 1920)
MIXED = "search-1"  # 这一组中间夹着变差的版本：第 2 版最高，后面几版先跌再涨，都没超过它


class World:
    """一组记录。patterns 是每道题在各版里的对错，比如 (0, 1, 1)，连同这样的题有几道。"""

    def __init__(self, path):
        run = json.loads(path.read_text(encoding="utf-8"))
        files = [{"agent.py": one} if isinstance(one, str) else one for one in run["chain"]]
        truth = run["truth"][:len(files)]
        self.name, self.last = path.stem, len(files) - 1
        self.patterns = Counter(tuple(int(version[item]) for version in truth) for item in truth[0])
        self.right = [mean(version.values()) for version in truth]
        self.lines = [added_lines(files[0], one) for one in files]
        self.lean = None  # 当时拼出来的“只留真有用的改动”：(比最后一版高多少, 多写的行是最后一版的几成)
        if run["lean"]:
            lean = {"agent.py": run["lean"]} if isinstance(run["lean"], str) else run["lean"]
            self.lean = mean(run["truth"][-1].values()) - self.right[-1], added_lines(files[0], lean) / max(self.lines[-1], 1)

    def draw(self, rng, count):
        return Counter(rng.choices(list(self.patterns), self.patterns.values(), k=count))


def worlds(least=1):
    found = [World(path) for path in sorted((HERE / "agent_runs").glob("*.json")) if json.loads(path.read_text(encoding="utf-8")).get("truth")]
    return [world for world in found if world.last >= least]


def low(seen, new, old, alpha):
    """新的至少比旧的高多少。alpha 是这一头允许出错的机会。"""
    return _low(sum(n for p, n in seen.items() if p[new] > p[old]), sum(n for p, n in seen.items() if p[new] < p[old]), seen.total(), alpha)


@lru_cache(None)
def _low(up, down, count, alpha):
    return last_look(Counter({1: up, -1: down, 0: count - up - down}), 2 * alpha * (1 - EARLY))[0]


# ---------- 停在哪一版 ----------

def near(seen, version, last, alpha):
    """能证明后面的每一版都最多比它好 3 个点。"""
    return all(low(seen, version, other, alpha) > -MARGIN for other in range(version + 1, last + 1))


def no_difference(seen, last):
    return next((k for k in range(last) if low(seen, last, k, RATE / 2) <= 0), last)


def step_back(seen, last):
    at = last
    while at and near(seen, at - 1, last, RATE * STOP):
        at -= 1
    return at


def earliest(seen, last):
    return next((k for k in range(last) if near(seen, k, last, RATE * STOP / last)), last)


RULES = {"看不出比最后一版差，就停在那": no_difference, "从最后一版往前退，退不动就停": step_back, "**从最早的找起，能证明差不到 3 点就停**": earliest}


def stops(job):
    """一组记录，抽 count 道题，各种规则停在哪。返回 {规则: [(比最后一版高多少, 比后面最好的低多少, 代码剩几成, 有没有提前停, 是不是停在第 2 版)]}。"""
    world, count = job
    rng, out = random.Random(f"{world.name}{count}"), {rule: [] for rule in RULES}
    for _ in range(REPEATS):
        seen = world.draw(rng, count)
        for rule, pick in RULES.items():
            k = pick(seen, world.last)
            out[rule].append((world.right[k] - world.right[-1], max(world.right[k:]) - world.right[k], world.lines[k] / max(world.lines[-1], 1), k < world.last, k == 2))
    return world.name, out


# ---------- 出错的机会怎么分 ----------

# 名字：(用几成的题, 整体分到几成, 逐处一起分到几成, 证实一处就把机会让给剩下的, 整体证实了才看逐处)
SPLITS = {"三问平分，还要留四分之一的题验证拼出来的代码（旧版）": (.75, None, None, False, False),
          "整体 4 成、逐处 4 成、停在哪 2 成": (1, .4, .4, False, False),
          f"**整体 {10 * WHOLE:.0f} 成、逐处 {10 * EACH:.0f} 成、停在哪 {10 * STOP:.0f} 成**": (1, WHOLE, EACH, False, False),
          "整体 3 成、逐处 5 成、停在哪 2 成，证实一处就把机会让给剩下的": (1, .3, .5, True, False),
          "先看整体，证实了才逐处看，机会不用分": (1, 1, 1, True, True)}


def proven(seen, last, whole, each, pass_on, gate):
    """证实了哪几处真有用。"""
    if whole is None:
        whole, each = 1 / (last + 1), last / (last + 1)
    settled = low(seen, last, 0, RATE * whole / 2) > 0 or low(seen, 0, last, RATE * whole / 2) > 0
    if gate and not settled:
        return set()
    if not pass_on:
        return {k for k in range(1, last + 1) if low(seen, k, k - 1, RATE * each / last / 2) > 0}
    pool, done, good, size = RATE * (1 if gate else each + whole / 2 * settled), set(), set(), -1
    while len(done) > size:
        size = len(done)
        for k in set(range(1, last + 1)) - done:
            better, worse = (low(seen, *pair, pool / (2 * last - len(done))) > 0 for pair in ((k, k - 1), (k - 1, k)))
            if better or worse:
                done.add(k)
                good |= {k} if better else set()
    return good


def splits(job):
    """一组记录，抽 count 道题，各种分法认出几处真改进。返回 ({分法: 认出几处}, 一共几处)。"""
    world, count = job
    real = {k for k in range(1, world.last + 1) if low(world.patterns, k, k - 1, RATE / 2) > 0}
    rng, found = random.Random(f"{world.name}{count}"), Counter()
    for _ in range(REPEATS):
        seen = world.draw(rng, count)
        fewer = Counter(rng.sample(list(seen.elements()), round(.75 * count)))
        for name, (part, *how) in SPLITS.items():
            found[name] += len(proven(fewer if part < 1 else seen, world.last, *how) & real)
    return found, REPEATS * len(real)


def cancel(seed):
    """第 1 处涨 8 个点，第 3 处跌 8 个点，整体看起来没变。800 道题，各种分法认不认得出第 1 处。"""
    rng, seen = random.Random(seed), Counter()
    for _ in range(800):
        answers = [rng.random() < .7]
        for gain in (.08, 0, -.08, 0):
            up, down = .04 + max(gain, 0), .04 + max(-gain, 0)
            answers.append(not answers[-1] if rng.random() < (down / .7 if answers[-1] else up / .3) else answers[-1])
        seen[tuple(map(int, answers))] += 1
    return {name: 1 in proven(seen, 4, *how) for name, (_, *how) in SPLITS.items()}


# ---------- 写成报告 ----------

def report():
    many, lean = worlds(2), [world for world in worlds() if world.lean]
    cells = [(world, count) for count in SIZES for world in many]
    with ProcessPoolExecutor() as pool:
        stopped, shares = list(pool.map(stops, cells)), list(pool.map(splits, cells))
        offset = list(pool.map(cancel, range(400), chunksize=20))
    fine = [world.lean for world in lean if world.name != "rag-2"]
    lines = ["# 为什么这样判", "",
             "由 `evaluation/choices.py` 生成。", "",
             f"AI 改一个程序，留下一串提交。这样的真实记录有 {len(worlds())} 组，每一版都答过同样的几百到一千道题。"
             f"这里把这些题当成全部的真相，每次随机抽一部分当考题，用不同的规则下判断，各重复 {REPEATS} 次，再看哪种规则判得准、损失小。加粗的是现在用的。", "",
             "**规则就是看着这批记录定的，所以这里的数字只说明为什么这样选，不能当成验证。**换新记录的验证见 [STOP.md](STOP.md)。", "",
             "## 不再自动拼代码", "",
             "旧版会把没证实的改动去掉，拼出一份“只留真有用的”代码。听起来很好，可是 AI 的改动常常缠在一起，后一处建立在前一处上面：", "",
             f"- 拼过 {len(lean)} 次，1 次拼坏了。没坏的 {len(fine)} 次，正确率平均比最后一版低 {-100 * mean(gap for gap, _ in fine):.1f} 个点，最多低 {-100 * min(gap for gap, _ in fine):.1f} 个点。",
             f"- 好处是多写的代码平均只剩 {mean(part for _, part in fine):.0%}。", "",
             "所以改成告诉用户“停在第几个提交就够了”。那一版本来就在 Git 里，也一起重考过，不会坏；代价是代码省得少一些。", "",
             "## 停在哪一版", "",
             f"{len(many)} 组有两个以上的提交。“最差的一组”指平均损失最大的那一组。最后一列是 {MIXED}：它的第 2 版正确率最高，后面先跌再涨，停在第 2 版才对。", "",
             "| 考题 | 规则 | 正确率比最后一版 | 最差的一组 | 能提前停 | 多写的代码剩 | 中间有变差的版本时，停对 |", "|---|---|---|---|---|---|---|"]
    for count in SIZES:
        groups = {name: out for (_, size), (name, out) in zip(cells, stopped) if size == count}
        for rule in RULES:
            rows = [row for out in groups.values() for row in out[rule]]
            lines.append(f"| {count} | {rule} | {100 * mean(row[0] for row in rows):+.2f} | {100 * min(mean(row[0] for row in out[rule]) for out in groups.values()):+.2f} | "
                         f"{mean(row[3] for row in rows):.0%} | {mean(row[2] for row in rows):.0%} | {mean(row[4] for row in groups[MIXED][rule]):.0%} |")
    lines += ["", "- “看不出差别”不等于“没有差别”：题少的时候，什么都看不出，第一种规则就会停得太早，掉分最多。要能**证明**差不到 3 个点才停。",
              "- 从最后一版往前退，中间只要夹着一个变差的版本就卡住了。从最早的找起没有这个问题，代价是每一版分到的机会少一些，题少时停得保守。",
              "", "## 允许出错的机会怎么分", "",
              "一份报告里的判断同时都对的把握是 95%，也就是一共只有 5% 的机会可以出错。三个问题怎么分这 5%，决定了同样多的题能认出几处真改进：", "",
              "| 分法 | " + " | ".join(f"{count} 道题" for count in SIZES) + " | 一处涨 8 点、一处跌 8 点，互相抵消时 |", "|---" * (len(SIZES) + 2) + "|"]
    for name in SPLITS:
        found = []
        for count in SIZES:
            some = [share for (_, size), share in zip(cells, shares) if size == count]
            found.append(f"{sum(one[name] for one, _ in some) / sum(total for _, total in some):.0%}")
        lines.append(f"| {name} | " + " | ".join(found) + f" | {mean(one[name] for one in offset):.0%} |")
    lines += ["", "- 最后一种认出的最多，可是好坏抵消时，它会因为整体没变就不再往下看。这正是最该逐处看的时候，所以没有用。",
              "- 倒数第二种多认出一点点，但“证实一处就把机会让给剩下的”以后，报告里写不出每一处的可信范围。范围比多认出那一点更有用。", ""]
    return "\n".join(lines)


if __name__ == "__main__":
    text = report()
    (HERE / "CHOICES.md").write_text(text, encoding="utf-8")
    print(text)
