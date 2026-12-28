"""模拟：编码智能体按“涨了就留”改另一个智能体，留下的改动有几个真有用，逐个复验能不能认出来。

用的就是 explore() 本身，包括逐个复验和精简版，只把“智能体答题”换成已知真假的随机数。
uv run --locked python evaluation/item_sim.py
"""

import math
import random
import re
from collections import Counter
from hashlib import blake2b
from pathlib import Path
from statistics import NormalDist
from unittest.mock import patch

from explore_sim import MemoryJournal

from research_loop import explore as module
from research_loop.evidence import bounds, hopeless
from research_loop.explore import BETTER, DEFAULTS, KEPT, UNSURE, WORSE, explore

HERE = Path(__file__).parent
IDEAS, REPEATS, START = 12, 200, 0.5
NONE = .002  # 影响不到 0.2 个百分点的当作没有影响
PLAN = DEFAULTS | {"goal": "模拟", "metric": "accuracy", "editable": ["agent.txt"], "locked": {}, "folder": ".", "ideas": IDEAS,
                   "workers": 1, "by_item": True, "screen_seeds": 1, "test_seeds": 12, "lean_seeds": 6}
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
    with patch.object(module, "run_once", lambda *a: answer(*a, rep=rep)):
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


def peeking(ways, streams=1500, batches=20):
    """两版其实一样好，每加 40 道题看一次，看到显著就停：各种看法下误报的比例。"""
    z, wrong = NormalDist().inv_cdf(.975), dict.fromkeys(ways, 0)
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
                _, low, high = bounds([1] * plus + [-1] * minus + [0] * (total - plus - minus), .05)
                if low > 0 or high < 0:
                    hit.add("ours")
        for name in hit:
            wrong[name] += 1
    return {name: count / streams for name, count in wrong.items()}


def early(gain, streams=250, most=480, alpha=.05 / 7):
    """16% 的题两版答得不一样，差额是 gain。每 40 道题看一次，返回做满和提前停两种做法的 (认出来的比例, 平均答几道题)。"""
    full, short = [0, 0], [0, 0]
    for s in range(streams):
        rng, diffs, hit, stop = random.Random(f"{gain}|{s}"), [], None, None
        while hit is None and len(diffs) < most:
            for _ in range(40):
                u = rng.random()
                diffs.append(1 if u < .08 + gain / 2 else -1 if u < .16 else 0)
            _, low, high = bounds(diffs, alpha)
            if low > 0 or high < 0:
                hit = len(diffs)
            elif stop is None and len(diffs) >= 120 and hopeless(diffs, alpha, most):
                stop = len(diffs)
        full[0] += hit is not None
        full[1] += hit or most
        short[0] += hit is not None and stop is None
        short[1] += stop or hit or most
    return [(found / streams, asked / streams) for found, asked in (full, short)]


def needed(gain, streams=100, most=6000, alpha=.05 / 7):
    """不提前停，要多少道题才能认出这么大的提升。返回 (一半的时候够, 八成的时候够)。"""
    stops = []
    for s in range(streams):
        rng, count = random.Random(f"needed|{gain}|{s}"), Counter()
        while count.total() < most:
            for _ in range(80):
                u = rng.random()
                count[1 if u < .08 + gain / 2 else -1 if u < .16 else 0] += 1
            if bounds(count, alpha)[1] > 0:
                break
        stops.append(count.total())
    stops.sort()
    return stops[streams // 2], stops[streams * 8 // 10]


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
    found = peeking(("naive", "ours"))
    lines += ["", "## 边加题边看结果", "",
              "两版其实一样好，每加 40 道题就看一次，最多 800 道，看到显著就停：", "",
              "| 看法 | 误报的比例 |", "|---|---|", f"| 普通的 95% 区间 | {found['naive']:.1%} |",
              f"| 本项目用的区间 | {found['ours']:.1%} |",
              "", "## 看不到希望就提前停", "",
              "一共 7 个比较，两版有 16% 的题答得不一样，每个比较最多 480 道题。"
              "真实差距就算比目前看到的大 1.5 倍标准误，做满也分不出好坏时，就不再加题：", "",
              "| 实际提升 | 做满：认出来 / 平均答题 | 提前停：认出来 / 平均答题 |", "|---|---|---|"]
    for gain in (0, .05, .08, .12):
        lines.append(f"| {100 * gain:.0f} 个百分点 | " + " | ".join(f"{a:.0%} / {n:.0f}" for a, n in early(gain)) + " |")
    lines += ["", "## 要出多少道题", "", "同样的条件，不提前停：", "",
              "| 想认出的提升 | 一半的时候够 | 八成的时候够 |", "|---|---|---|"]
    lines += [f"| {100 * gain:.0f} 个百分点 | {a} 道 | {b} 道 |" for gain in (.03, .05, .08, .12) for a, b in [needed(gain)]]
    lines.append("")
    return "\n".join(lines)


if __name__ == "__main__":
    text = table()
    (HERE / "ITEM_SIM.md").write_text(text, encoding="utf-8")
    print(text)
