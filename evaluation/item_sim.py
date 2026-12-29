"""模拟：编码智能体按“涨了就留”改另一个智能体，留下的改动有几个真有用，逐个复验能不能认出来。

用的就是 explore() 本身，包括逐个复验和精简版，只把“智能体答题”换成已知真假的随机数。
uv run --locked python evaluation/item_sim.py
"""

import math
import random
import re
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from hashlib import blake2b
from itertools import product
from pathlib import Path
from statistics import NormalDist
from unittest.mock import patch

from explore_sim import MemoryJournal

from research_loop import lab
from research_loop.evidence import EARLY, bounds, hopeless, last_look
from research_loop.explore import explore
from research_loop.lab import BETTER, KEPT, UNSURE, WORSE
from research_loop.plan import DEFAULTS

HERE = Path(__file__).parent
IDEAS, REPEATS, START = 12, 200, 0.5
NONE = .002  # 影响不到 0.2 个百分点的当作没有影响
PLAN = DEFAULTS | {"goal": "模拟", "metric": "accuracy", "editable": ["agent.txt"], "locked": {}, "entry": [], "folder": ".",
                   "ideas": IDEAS, "workers": 1, "by_item": True, "screen_seeds": 1, "test_seeds": 12, "lean_seeds": 6}
EMPTY = {"agent.txt": "\n\n\n".join(f"第 {i} 处：" for i in range(IDEAS)) + "\n"}


def changes(files):
    """每个改动写成“答错变答对的概率/答对变答错的概率”，各占一处，互不缠绕。"""
    return [(name, float(up), float(down)) for name, up, down in
            re.findall(r"第 (\d+) 处：([\d.]+)/([\d.]+)", files["agent.txt"])]


def truth(files):
    """这版智能体在无穷多道题上的准确率。"""
    level = START
    for _, up, down in changes(files):
        level += (1 - level) * up - level * down
    return level


def luck(*parts):
    """同样的题、同样的改动，运气总一样；不同的互相独立。不能用 crc32 这类哈希，它们的结果彼此关联。"""
    return int.from_bytes(blake2b("|".join(map(str, parts)).encode(), digest_size=7).digest(), "big") / 2 ** 56


def answer(plan, files, split, seed, isolated, rep=0):
    steps, items = changes(files), {}
    for i in range(50 if split == "dev" else 40):
        item = f"{rep}-{split}-{seed}-{i}"
        right = luck(item) < START
        for name, up, down in steps:
            right = luck(item, name, down) >= down if right else luck(item, name, up) < up
        items[item] = int(right)
    return {"status": "ok", "seconds": 0, "value": sum(items.values()) / len(items), "items": items}


def proposer(rng, useful):
    """没有指明有用时，一半没有影响、一半有害。任何改动都会让一些题碰巧翻转。"""
    def propose(plan, files, history, broken, on_call):
        gain = rng.uniform(.03, .15) if rng.random() < useful else rng.choice((0, -rng.uniform(.02, .1)))
        flips, level = abs(gain) + .12, truth(files)  # 翻转的题占比，其中一部分变对、一部分变错，差额就是 gain
        up, down = (flips + gain) / 2 / (1 - level), (flips - gain) / 2 / level
        text = files["agent.txt"].replace(f"第 {len(history)} 处：", f"第 {len(history)} 处：{up:.5f}/{down:.5f}")
        return {"idea": "改动", "files": {"agent.txt": text}}
    return propose


def one(rep, useful):
    journal = MemoryJournal()
    with patch.object(lab, "run_once", lambda *a: answer(*a, rep=rep)):
        explore(journal, PLAN, EMPTY, propose=proposer(random.Random(f"{useful}{rep}"), useful), isolated=False)
    chain, claimed, proofs, lean, sizes = [EMPTY], 0, {}, None, []
    ideas = {}
    for row in journal.rows:
        c = row["content"]
        if c.get("kind") == "idea":
            ideas[c["index"]] = c["files"]
        elif c.get("kind") == "verdict" and c["outcome"] == KEPT:
            chain.append(ideas[c["index"]])
            claimed += c["screen"]
        elif c.get("kind") == "proof":
            proofs[c["key"].removeprefix("proof-")] = c
        elif c.get("kind") == "lean" and c["gone"]:
            lean = c["files"]
        elif c.get("row") and c["split"] == "test":
            sizes.append(len(c["row"]["items"]))
    gains = [truth(b) - truth(a) for a, b in zip(chain, chain[1:])]
    said = [proofs[str(i)]["verdict"] for i in range(1, len(chain))]
    seen = [(proofs[name]["looks"][-1], gain) for name, gain in
            [("all", truth(chain[-1]) - START), *((str(i), g) for i, g in enumerate(gains, 1))]] if gains else []
    return {"kept": len(gains), "good": sum(g > NONE for g in gains), "bad": sum(g < -NONE for g in gains),
            "missed": any(not look["low"] <= gain <= look["high"] for look, gain in seen),
            "claimed": claimed, "real": truth(chain[-1]) - START,
            "better": said.count(BETTER), "worse": said.count(WORSE), "unsure": said.count(UNSURE),
            "wrong": sum(s == BETTER and g <= NONE or s == WORSE and g >= -NONE for s, g in zip(said, gains)),
            "big": sum(g >= .08 for g in gains), "big_found": sum(g >= .08 and s == BETTER for s, g in zip(said, gains)),
            "lean": (truth(lean) - START, truth(chain[-1]) - START) if lean else None, "questions": sum(sizes)}


def peeking(streams=1500, batches=20):
    """两版其实一样好，每加 40 道题看一次，看到显著就停：普通的区间和本项目的做法，误报的比例。"""
    z, wrong = NormalDist().inv_cdf(.975), Counter()
    for s in range(streams):
        rng, plus, minus, hit = random.Random(s), 0, 0, set()
        for n in range(1, batches + 1):
            for _ in range(40):
                u = rng.random()
                plus, minus = plus + (u < .08), minus + (.08 <= u < .16)
            total, center = 40 * n, (plus - minus) / (40 * n)
            if abs(center) > z * math.sqrt(max((plus + minus) / total - center ** 2, 0) / total):
                hit.add("naive")
            if n % 4 == 0 and "ours" not in hit:  # 每批都看也一样，这里少算几次省时间
                _, low, high = bounds(Counter({1: plus, -1: minus, 0: total - plus - minus}), .05, done=n == batches)
                if low > 0 or high < 0:
                    hit.add("ours")
        wrong.update(hit)
    return {name: wrong[name] / streams for name in ("naive", "ours")}


def power(job, streams=400, looks=12, alpha=.05 / 7):
    """两版差 gain，最多答 most 道题，分 12 批看。返回 (认出来的比例, 平均答几道题)。

    save 为假时不留最后一次检验，也不提前停，全部错误率都用在随时可看的检验上，用来对比。
    decimal 为假时 16% 的题对错不一样；为真时 20% 的题得分不一样，一半差 1 分、一半差 0.5 分。
    """
    gain, most, save, decimal = job
    each, sizes = (.1 + gain / 1.5, (1, .5)) if decimal else (.08 + gain / 2, (1,))
    found = asked = 0
    for s in range(streams):
        rng, diffs = random.Random(f"{gain}|{most}|{s}"), []
        for look in range(1, looks + 1):
            for _ in range(most // looks):
                u = rng.random()
                diffs.append(rng.choice(sizes) if u < each else -rng.choice(sizes) if u < (.2 if decimal else .16) else 0)
            low = bounds(diffs, alpha, done=look == looks)[1] if save else bounds(diffs, alpha / EARLY)[1]
            if low > 0 or save and look >= 3 and hopeless(diffs, alpha, most):
                break
        found, asked = found + (low > 0), asked + len(diffs)
    return found / streams, asked / streams


def false_alarm(compared, most=1000):
    """两版一样好时，变了的题里变好变坏各一半。对每种“变了几道题”，算最后一次检验误报的概率占允许值的几成，取最大的。"""
    alpha, up, worst = .05 / compared * (1 - EARLY), 0, 0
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
    """真实情况是“变好的题占 better、变坏的占 worse”时，最后一次检验的区间漏掉真实差距的概率占允许值的几成。

    把 n 道题所有可能的结果加起来算，不靠随机。返回最大的一种：(几成, better, worse)。
    """
    n, compared = job
    alpha, logs = .05 / compared * (1 - EARLY), [math.lgamma(k + 1) for k in range(n + 1)]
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


def table():
    lines = ["# 模拟：智能体改智能体，哪些改动真有用", "",
             f"由 `evaluation/item_sim.py` 生成。每次提 {IDEAS} 个想法，用同样的 50 道开发题各跑一次，涨了就留；"
             f"再换没见过的题逐个复验，每版最多 480 道；最后只留真有用的，换新题再验。各重复 {REPEATS} 次。"
             "真有用的改动提升 3 到 15 个百分点，有害的下降 2 到 10 个百分点，每个改动另外会让约 12% 的题碰巧翻转，对错相抵。", "",
             "| | 没有一个想法真的有用 | 四分之一的想法真的有用 |", "|---|---|---|"]
    columns = [[one(rep, useful) for rep in range(REPEATS)] for useful in (0, .25)]

    def total(rows, name):
        return sum(r[name] for r in rows)

    def each(label, make):
        lines.append(f"| {label} | " + " | ".join(make(rows) for rows in columns) + " |")
    each("“涨了就留”平均留下几个改动", lambda r: f"{total(r, 'kept') / REPEATS:.1f}")
    each("其中真有用的 / 没有影响的 / 有害的", lambda r: f"{total(r, 'good') / REPEATS:.1f} / "
         f"{(total(r, 'kept') - total(r, 'good') - total(r, 'bad')) / REPEATS:.1f} / {total(r, 'bad') / REPEATS:.1f}")
    each("开发题上看起来涨了", lambda r: f"{100 * total(r, 'claimed') / REPEATS:+.1f} 个百分点")
    each("实际涨了", lambda r: f"{100 * total(r, 'real') / REPEATS:+.1f} 个百分点")
    each("复验标为真有用 / 变差了 / 看不出", lambda r: " / ".join(f"{total(r, k) / REPEATS:.1f}" for k in ("better", "worse", "unsure")))
    each("标错的（全部标签里）", lambda r: f"{total(r, 'wrong')} / {total(r, 'better') + total(r, 'worse')}")
    each("至少标错一个的次数", lambda r: f"{sum(x['wrong'] > 0 for x in r) / REPEATS:.1%}")
    each("有任何一个区间没包住实际差距的次数", lambda r: f"{total(r, 'missed') / REPEATS:.1%}")
    each("提升 8 个百分点以上的改动，认出来的比例", lambda r: f"{total(r, 'big_found') / total(r, 'big'):.0%}" if total(r, "big") else "没有")
    each("做出精简版的次数", lambda r: f"{sum(x['lean'] is not None for x in r) / REPEATS:.0%}")
    each("精简版实际涨了 / 同一批全部留下时实际涨了", lambda r: (lambda x: " / ".join(
        f"{100 * sum(p[i] for p in x) / len(x):+.1f}" for i in (0, 1)) + " 个百分点" if x else "没有")([x["lean"] for x in r if x["lean"]]))
    each("复验平均每次答多少题", lambda r: f"{total(r, 'questions') / REPEATS:.0f}")
    found, gains, sizes, few = peeking(), (0, .03, .05, .08, .12), (240, 480, 960, 1920), (1, 3, 7, 15, 30)
    cells = list(product(gains, sizes, (True,), (False,))) + list(product(gains, (480,), (False,), (False, True))) + list(product(gains, (480,), (True,), (True,)))
    cases = list(product((60, 120, 240), (1, 7, 20)))
    with ProcessPoolExecutor() as pool:
        seen, alarms, gaps = dict(zip(cells, pool.map(power, cells))), list(pool.map(false_alarm, few)), dict(zip(cases, pool.map(missed, cases)))
    lines += ["", "## 边加题边看结果", "",
              "两版其实一样好，每加 40 道题就看一次，最多 800 道，看到显著就停：", "",
              "| 看法 | 误报的比例 |", "|---|---|", f"| 普通的 95% 区间 | {found['naive']:.1%} |",
              f"| 本项目的做法 | {found['ours']:.1%} |",
              "", "## 多少道题能认出多大的提升", "",
              "一共 7 个比较，两版有 16% 的题答得不一样，分 12 批看，看不到希望就提前停。每格是认出来的比例，括号里是平均答了几道题：", "",
              "| 实际提升 | " + " | ".join(f"最多 {most} 道" for most in sizes) + " |", "|---" * (1 + len(sizes)) + "|"]
    lines += [f"| {100 * gain:.0f} 个百分点 | " + " | ".join("{:.0%}（{:.0f}）".format(*seen[gain, most, True, False]) for most in sizes) + " |" for gain in gains]
    lines += ["", "## 为什么要留一次到最后", "",
              f"错误率分成两份：{EARLY:.0%} 给中途查看，其余留到事先定好的题全部答完时检验一次。"
              "同样最多 480 道题，和全部用在随时可看的检验上相比（后者还没有提前停，答的题更多）：", "",
              "| 实际提升 | 全部用在随时可看的检验上 | 留一次到最后 | 得分带小数：随时可看 | 得分带小数：留一次到最后 |", "|---|---|---|---|---|"]
    lines += [f"| {100 * gain:.0f} 个百分点 | " + " | ".join(f"{seen[gain, 480, save, decimal][0]:.0%}" for decimal in (False, True) for save in (False, True)) + " |"
              for gain in gains]
    top, better, worse = max(gaps.values())
    lines += ["", "## 最后一次检验，逐个核算", "", "不靠随机数，把所有可能的结果加起来算：", "",
              f"- 两版一样好时，误报的概率最多是允许值的 {max(alarms):.1%}。算了 1 到 1000 道题变了、{few[0]} 到 {few[-1]} 个比较的每一种。",
              f"- 区间漏掉真实差距的概率，最多是允许值的 {top:.0%}（{100 * better:.0f}% 的题变好、{100 * worse:.0f}% 的题变坏时）。"
              f"算了 60、120、240 道题，1、7、20 个比较，变好和变坏的比例从 0 到 90%。",
              "- 这种算法只用于每道题非对即错的打分。得分带小数时，最后一次仍然是下注式检验，误报的上限由数学证明保证，不用核算。"]
    lines.append("")
    return "\n".join(lines)


if __name__ == "__main__":
    text = table()
    (HERE / "ITEM_SIM.md").write_text(text, encoding="utf-8")
    print(text)
