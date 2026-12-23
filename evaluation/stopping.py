"""模拟：两个方法其实一样好时，不同的加种子做法会得出多少次“A 更好”。

uv run --locked python evaluation/stopping.py
"""

import random
from pathlib import Path

from research_loop.check import HOLDS, REFUTED, judge
from research_loop.study import schedule

HERE = Path(__file__).parent
PLAN = {"first_seeds": 5, "max_seeds": 30}
TRIALS = 2000


def draw(rng, gap, n):
    """同一个种子下两个方法有共同的波动，所以按种子配对。返回两组分数。"""
    shared = [rng.gauss(0, 1) for _ in range(n)]
    return [s + gap + rng.gauss(0, 1) for s in shared], [s + rng.gauss(0, 1) for s in shared]


def until_significant(rng, gap):
    a, b = draw(rng, gap, 5)
    while judge(a, b, True)[0] != HOLDS and len(a) < 30:
        more = draw(rng, gap, 1)
        a, b = a + more[0], b + more[1]
    return judge(a, b, True)[0] == HOLDS, len(a)


def fixed(rng, gap):
    return judge(*draw(rng, gap, 30), True)[0] == HOLDS, 30


def planned_looks(rng, gap):
    a, b = draw(rng, gap, PLAN["max_seeds"])
    points = schedule(PLAN)
    for n in points:
        verdict = judge(a[:n], b[:n], True, len(points))[0]
        if verdict in (HOLDS, REFUTED):
            break
    return verdict == HOLDS, n


WAYS = {"每次加一个种子，显著就停": until_significant, "一开始就定好 30 个": fixed,
        "本项目：定好在 5、10、20、30 个时看": planned_looks}


def table():
    lines = ["# 加种子的方式会不会制造假结论", "",
             "由 `evaluation/stopping.py` 生成。分数是模拟的正态分布，每格 2000 次。"
             "差距以单次运行的随机波动为单位；差距为 0 时，得出“A 更好”就是假结论。", "",
             "| 做法 | 差距 0：假结论 | 差距 0.8：找到真差距 | 差距 1.5：找到真差距 | 平均种子数（0 / 0.8 / 1.5） |",
             "|---|---|---|---|---|"]
    for name, way in WAYS.items():
        rates, sizes = [], []
        for gap in (0, .8, 1.5):
            rng = random.Random(f"{gap}")
            out = [way(rng, gap) for _ in range(TRIALS)]
            rates.append(sum(o[0] for o in out) / TRIALS)
            sizes.append(sum(o[1] for o in out) / TRIALS)
        lines.append(f"| {name} | " + " | ".join(f"{r:.1%}" for r in rates) + " | "
                     + " / ".join(f"{s:.0f}" for s in sizes) + " |")
    lines += ["", "也试过“先用 5 个种子试跑估算数量，结论只看新种子”。假结论很少，但真差距多半也找不到，"
              "因为试跑只有 5 个种子，经常估错，所以没有采用。"]
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    text = table()
    (HERE / "STOPPING.md").write_text(text, encoding="utf-8")
    print(text)
