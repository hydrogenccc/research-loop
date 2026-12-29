"""模拟：智能体提一串真假混合的改动，不同的留下规则各留下多少真改进、多少假改进。

用的就是 explore() 本身，只把“训练一次”换成已知真实水平加随机波动。
uv run --locked python evaluation/explore_sim.py
"""

import random
from pathlib import Path
from unittest.mock import patch

from research_loop import lab
from research_loop.explore import explore
from research_loop.lab import KEPT
from research_loop.plan import DEFAULTS
from research_loop.view import overview

HERE = Path(__file__).parent
IDEAS, REPEATS = 20, 400
PLAN = DEFAULTS | {"goal": "模拟", "metric": "m", "editable": ["m.txt"], "locked": {}, "entry": [], "folder": ".",
                   "ideas": IDEAS, "workers": 1}


class MemoryJournal:
    path = Path("memory")  # 不写文件，只用来拼给人看的命令

    def __init__(self):
        self.rows = []

    def create_campaign(self, *args):
        pass

    def append_artifact(self, item):
        self.rows.append({"id": item.id, "stage": item.stage.value, "content": item.content,
                          "created_at": item.created_at})

    def list_campaigns(self):
        return []

    def list_artifacts(self, _):
        return list(self.rows)


def level(files):
    return float(files["m.txt"].split()[0])


trainings = 0


def train(plan, files, split, seed, isolated):
    """同一个种子下各版本有共同的波动，每个版本另有自己的波动。单次波动的标准差是 1。"""
    global trainings
    trainings += 1
    own = random.Random(f"{files['m.txt']}|{split}|{seed}").gauss(0, 1)
    return {"status": "ok", "seconds": 0, "value": level(files) + random.Random(seed).gauss(0, 1) + own}


def proposer(rng, chance):
    """大多数改动没用或有害，少数真的有用。大小以单次波动为单位。"""
    def propose(plan, files, history, broken, on_call):
        gain = rng.uniform(.5, 2) if rng.random() < chance else rng.choice((0, 0, -.5, -1))
        return {"idea": "改动", "files": {"m.txt": f"{level(files) + gain} {rng.random()}"}}
    return propose


def greedy(plan, propose, start, seeds=1):
    """常见做法：每个想法跑一次（或几次取平均），分数涨了就留下。"""
    def average(files):
        return sum(train(plan, files, "dev", s, False)["value"] for s in range(seeds)) / seeds
    best, score, kept = start, average(start), []
    for _ in range(plan["ideas"]):
        new = propose(plan, best, [], None, None)["files"]
        value = average(new)
        if value > score:
            kept.append(level(new) - level(best))
            best, score = new, value
    return kept, level(best), level(best)


def guarded(plan, propose, start):
    """返回 (单独证实的改动, 交出的代码水平, 探索时最好的水平)。整体没有证实就不交出代码。"""
    journal = MemoryJournal()
    with patch.object(lab, "run_once", train):
        study = explore(journal, plan, start, propose=propose, isolated=False)
    view, proven, now = overview(journal, study), [], level(start)
    for item in view["ideas"]:
        if item["outcome"] == KEPT:
            after = float(next(x for x in item["diff"].splitlines() if x.startswith("+") and x[1:2] != "+")[1:].split()[0])
            if item["proof"] and item["proof"]["proven"]:
                proven.append(after - now)
            now = after
    return proven, now if view["whole"] and view["whole"]["proven"] else level(start), now


def measure(way, chance):
    global trainings
    good = bad = harmful = trainings = 0
    share = gain = 0.0
    for i in range(REPEATS):
        kept, final, _ = way(PLAN, proposer(random.Random(f"{chance}{i}"), chance), {"m.txt": "0.0 start"})
        wrong = sum(g <= 0 for g in kept)
        good, bad, harmful = good + len(kept) - wrong, bad + wrong, harmful + sum(g < 0 for g in kept)
        share, gain = share + (wrong / len(kept) if kept else 0), gain + final
    return [x / REPEATS for x in (good, bad, harmful, share, gain, trainings)]


WAYS = {"跑一次，涨了就留": greedy, "跑 3 次取平均，涨了就留": lambda *a: greedy(*a, seeds=3),
        "跑 9 次取平均，涨了就留": lambda *a: greedy(*a, seeds=9), "本项目": guarded,
        "本项目，不逐个复验": lambda plan, *a: guarded(plan | {"prove_each": False}, *a)}


def table():
    lines = ["# 模拟：说有用的改动，有多少真的有用", "",
             f"由 `evaluation/explore_sim.py` 生成。每次探索提 {IDEAS} 个想法，各重复 {REPEATS} 次。"
             "改动的大小以单次运行的随机波动为单位，真改进在 0.5 到 2 之间。"
             "“涨了就留”把留下的都当作有用；本项目只把单独证实的算作有用，最终提升按交出的代码算。", ""]
    for chance, title in ((0, "没有一个想法真的有用"), (.25, "四分之一的想法真的有用")):
        lines += [f"## {title}", "", "| 做法 | 声称有用、确实有用 | 声称有用、其实没用 | 其中有害的 | 假改进占比 | 最终真实提升 | 训练次数 |",
                  "|---|---|---|---|---|---|---|"]
        for name, way in WAYS.items():
            good, bad, harmful, share, gain, runs = measure(way, chance)
            lines.append(f"| {name} | {good:.2f} | {bad:.2f} | {harmful:.2f} | {share:.1%} | {gain:+.2f} | {runs:.0f} |")
        lines.append("")
    return "\n".join(lines)


if __name__ == "__main__":
    text = table()
    (HERE / "EXPLORE_SIM.md").write_text(text, encoding="utf-8")
    print(text)
