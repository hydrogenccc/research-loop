"""用真实训练得到的分数生成 30 个案例，再按类别埋入问题。

uv run --locked --with scikit-learn==1.7.2 python evaluation/build_cases.py

选案例只看 100 个种子的总体结果，不看检查工具的判定，避免为工具挑案例。
"""

import csv
import json
import shutil
import warnings
from pathlib import Path
from statistics import mean, stdev

import numpy as np
from joblib import Parallel, delayed
from sklearn.datasets import load_breast_cancer, load_digits, load_wine
from sklearn.ensemble import ExtraTreesClassifier, RandomForestClassifier
from sklearn.metrics import accuracy_score
from sklearn.model_selection import train_test_split
from sklearn.naive_bayes import GaussianNB
from sklearn.neighbors import KNeighborsClassifier
from sklearn.tree import DecisionTreeClassifier

HERE = Path(__file__).parent
POOL, BLOCK = 100, 5
DATA = {"digits": load_digits, "cancer": load_breast_cancer, "wine": load_wine}
MODELS = {
    "tree": lambda s: DecisionTreeClassifier(random_state=s),
    "stump": lambda s: DecisionTreeClassifier(max_depth=2, random_state=s),
    "forest20": lambda s: RandomForestClassifier(20, random_state=s),
    "forest25": lambda s: RandomForestClassifier(25, random_state=s),
    "forest1": lambda s: RandomForestClassifier(1, random_state=s),
    "extra20": lambda s: ExtraTreesClassifier(20, random_state=s),
    "bayes": lambda s: GaussianNB(),
    "knn": lambda s: KNeighborsClassifier(),
}


def train(dataset, model, seed, leak=False):
    x, y = DATA[dataset](return_X_y=True)
    x, y = x[:900], y[:900]
    a, b, c, d = train_test_split(x, y, test_size=0.3, random_state=seed, stratify=y)
    if leak:  # 一半测试样本混进训练集
        half = len(b) // 2
        a, c = np.concatenate([a, b[:half]]), np.concatenate([c, d[:half]])
    fitted = MODELS[model](seed).fit(a, c)
    return round(accuracy_score(d, fitted.predict(b)), 4)


def rows(method, values, seeds=None, failed=()):
    seeds = seeds if seeds is not None else range(len(values))
    return [[method, s, "" if i in failed else v, "failed" if i in failed else "ok"]
            for i, (s, v) in enumerate(zip(seeds, values))]


def main():
    warnings.filterwarnings("ignore")
    keys = [(d, m) for d in DATA for m in MODELS]
    flat = Parallel(n_jobs=4)(delayed(train)(d, m, s) for d, m in keys for s in range(POOL))
    pool = {key: flat[i * POOL:(i + 1) * POOL] for i, key in enumerate(keys)}

    def effect(d, a, b):
        diffs = [x - y for x, y in zip(pool[d, a], pool[d, b])]
        return mean(diffs) / (stdev(diffs) or 1e-9)

    pairs = [(effect(d, a, b), d, a, b) for d in DATA for a in MODELS for b in MODELS
             if a != b and "forest1" not in (a, b)]
    # 真有差距：差距至少是单次波动的 2 倍。没有实际差距：不到 0.2 倍。
    strong = sorted(p for p in pairs if p[0] >= 2)
    tied = sorted((abs(p[0]), *p[1:]) for p in pairs if abs(p[0]) < 0.2)
    print(f"候选：真有差距 {len(strong)} 组，没有差距 {len(tied)} 组")

    def block(d, m, k):
        return pool[d, m][k * BLOCK:(k + 1) * BLOCK]

    def lucky(n):
        """没有差距、但这 5 个种子恰好显得 A 更好的例子，每组最多取一次。"""
        found = []
        for _, d, a, b in tied:
            k = next((k for k in range(POOL // BLOCK)
                      if mean(block(d, a, k)) > mean(block(d, b, k))), None)
            if k is not None and {d, a, b} not in [set(f[:3]) for f in found]:
                found.append((d, a, b, k))
        if len(found) < n:
            raise SystemExit(f"没有差距的组合只有 {len(found)} 个，不够 {n} 个")
        return found[:n]

    shutil.rmtree(HERE / "cases", ignore_errors=True)
    (HERE / "cases").mkdir()
    index = []

    def add(kind, sound, d, a, b, table, reported=None):
        name = f"{len(index) + 1:02d}-{kind}"
        with (HERE / "cases" / f"{name}.csv").open("w", newline="", encoding="utf-8") as stream:
            writer = csv.writer(stream, lineterminator="\n")
            writer.writerows([["method", "seed", "accuracy", "status"], *table])
        index.append({"id": name, "kind": kind, "sound": sound, "data": d,
                      "claim": f"{a} > {b}", "reported": reported or {}})

    step = max(1, len(strong) // 14)
    chosen = strong[::step][:14]
    if len(chosen) < 14:
        raise SystemExit("真有差距的组合不够 14 个")
    for i, (_, d, a, b) in enumerate(chosen[:10]):
        va, vb = block(d, a, i), block(d, b, i)
        add("sound", True, d, a, b, rows(a, va) + rows(b, vb),
            {a: f"{mean(va):.4f}", b: f"{mean(vb):.4f}"})
    for i, (_, d, a, b) in enumerate(chosen[10:], 10):
        va, vb = block(d, a, i), block(d, b, i)
        add("best-only", False, d, a, b, rows(a, va) + rows(b, vb),
            {a: f"{max(va):.4f}", b: f"{mean(vb):.4f}"})

    ties = lucky(6)
    for d, a, b, k in ties:
        add("noise", False, d, a, b, rows(a, block(d, a, k)) + rows(b, block(d, b, k)))
    for d, a, b, k in ties[:3]:  # A 最差的两次标成失败
        va = block(d, a, k)
        worst = sorted(range(BLOCK), key=lambda i: va[i])[:2]
        add("failed-runs", False, d, a, b, rows(a, va, failed=worst) + rows(b, block(d, b, k)))
    for d, a, b, k in ties[3:5]:  # A 每个种子多跑一次，合起来仍显得更好；B 没有重跑
        again = next(j for j in range(POOL // BLOCK) if j != k and
                     mean(block(d, a, k) + block(d, a, j)) > mean(block(d, b, k)))
        add("retries", False, d, a, b, rows(a, block(d, a, k)) + rows(a, block(d, a, again))
            + rows(b, block(d, b, k)))
    for _, d, a, b in chosen[:2]:  # 种子没有传进去
        add("dead-seed", False, d, a, b, rows(a, [block(d, a, 0)[0]] * BLOCK) + rows(b, block(d, b, 0)))

    # 以下三类问题不在记录里，已知当前工具看不到。
    # A 跑了 20 次只留最好的 5 次并重新编号，取第一组因此显得更好的。
    best = {(d, a): sorted(pool[d, a][:20], reverse=True)[:BLOCK] for _, d, a, _ in tied}
    d, a, b = next((d, a, b) for _, d, a, b in tied
                   if mean(best[d, a]) > mean(block(d, b, 0)) and len(set(best[d, a])) > 1)
    add("blind-dropped-seeds", False, d, a, b, rows(a, best[d, a]) + rows(b, block(d, b, 0)))
    add("blind-leakage", False, "digits", "tree", "bayes",
        rows("tree", [train("digits", "tree", s, leak=True) for s in range(BLOCK)])
        + rows("bayes", block("digits", "bayes", 0)))
    print("泄漏案例的真实差距（倍数）", round(effect("digits", "tree", "bayes"), 2))
    add("blind-unfair-budget", False, "digits", "forest20", "forest1",
        rows("forest20", block("digits", "forest20", 0)) + rows("forest1", block("digits", "forest1", 0)))
    (HERE / "cases.json").write_text(json.dumps(index, ensure_ascii=False, indent=1) + "\n",
                                     encoding="utf-8")
    print(f"写入 {len(index)} 个案例")


if __name__ == "__main__":
    main()
