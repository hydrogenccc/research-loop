"""可重复性检验：用前 5 个种子下结论，再看没用过的后 5 个种子是否同意。

uv run --locked python evaluation/replication.py

数据是 kapacc/pullm 公开的逐种子记录（6 个文本数据集、6 种方法、10 个种子）。
原仓库没有写许可，所以这里不附带数据，运行时按固定版本下载并核对指纹。
"""

import csv
import hashlib
import io
from collections import defaultdict
from itertools import permutations
from pathlib import Path
from statistics import mean
from urllib.request import urlopen

from research_loop.check import HOLDS, judge

COMMIT = "ed2955844ab744742c1c73bafa6f39c263a76263"
URL = f"https://raw.githubusercontent.com/kapacc/pullm/{COMMIT}/outputs/benchmark_runs.csv"
SHA256 = "c314e182c43e7885e5e54118b31b2c8e18fd082461d13f04f77fe47e374a3239"
METRICS = ("auc", "pr_auc")


def fetch():
    with urlopen(URL, timeout=60) as response:
        raw = response.read()
    if hashlib.sha256(raw).hexdigest() != SHA256:
        raise SystemExit("下载的数据和评测时用的不一致，停止")
    return list(csv.DictReader(io.StringIO(raw.decode())))


def study(rows, metric, first, second):
    """返回每条“A 平均更好”的结论：(是否放行, 后一半的差距, 数据集)。"""
    table = defaultdict(dict)
    for row in rows:
        setting = (row["dataset"], row["c_calc"], row["labelling_strategy"])
        table[setting, row["method"]][row["seed"]] = float(row[metric])
    methods = sorted({row["method"] for row in rows})
    out = []
    for setting in sorted({key[0] for key in table}):
        for a, b in permutations(methods, 2):
            x, y = table[setting, a], table[setting, b]
            seen = [x[s] for s in first], [y[s] for s in first]
            if mean(seen[0]) <= mean(seen[1]):
                continue
            later = mean(x[s] for s in second) - mean(y[s] for s in second)
            distinct = min(len(set(v)) for v in seen) > 1
            out.append((distinct and judge(*seen, True)[0] == HOLDS, later, setting[0]))
    return out


def rate(claims):
    failed = sum(later <= 0 for _, later, _ in claims)
    return f"{failed}/{len(claims)}（{failed / len(claims):.1%}）" if claims else "0/0"


def main():
    rows = fetch()
    seeds = [str(i) for i in range(1, 11)]
    halves = (seeds[:5], seeds[5:])
    lines = ["# 可重复性检验", "", "由 `evaluation/replication.py` 生成。数据来自 "
             f"[kapacc/pullm](https://github.com/kapacc/pullm/tree/{COMMIT})，没有人为埋入问题。", "",
             "先用 5 个种子找出所有“A 平均比 B 好”的结论，再用另外 5 个种子验证。"
             "差距消失或反过来，就算没有重复出来。", "",
             "| 指标 | 用哪一半下结论 | 只比平均值，没重复出来 | 工具放行的，没重复出来 | 工具拦下的，没重复出来 |",
             "|---|---|---|---|---|"]
    for metric in METRICS:
        for label, (first, second) in (("前 5 个", halves), ("后 5 个", halves[::-1])):
            claims = study(rows, metric, first, second)
            passed = [c for c in claims if c[0]]
            blocked = [c for c in claims if not c[0]]
            lines.append(f"| {metric} | {label} | {rate(claims)} | {rate(passed)} | {rate(blocked)} |")
    lines += ["", "怎么读：",
              "- 同一批数据里的结论互相关联，不能当成几百个独立样本，所以这里不给显著性。",
              "- 被拦下的结论多数方向仍然是对的。“证据不足”不等于“结论是错的”，只表示这 5 个种子还不够。",
              "- 只用到了种子波动和种子是否生效这两项检查，没有测漏报和预算。"]
    text = "\n".join(lines) + "\n"
    (Path(__file__).parent / "REPLICATION.md").write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
