"""在 30 个案例上比较 research-loop check 和两种更简单的做法，写出 RESULTS.md。

uv run --locked python evaluation/run_eval.py
"""

import json
from collections import defaultdict
from pathlib import Path
from statistics import mean

from research_loop.check import HOLDS, _align, check, judge

HERE = Path(__file__).parent
METHODS = ("只比平均值", "只做显著性检验", "research-loop check")


def accepts(case):
    """每种做法是否放行这条结论。"""
    path = HERE / "cases" / f"{case['id']}.csv"
    report = check(path, case["claim"], "accuracy", reported=case["reported"])
    arms = {}
    for method in (report.better, report.worse):
        by_seed = defaultdict(list)
        for run in report.comparisons[0].runs:
            if run.method == method and run.value is not None:
                by_seed[run.seed].append(run.value)
        arms[method] = {seed: mean(values) for seed, values in by_seed.items()}
    a, b = arms[report.better], arms[report.worse]
    return (mean(a.values()) > mean(b.values()), judge(*_align(a, b, True))[0] == HOLDS,
            report.clean), report


def main():
    cases = json.loads((HERE / "cases.json").read_text(encoding="utf-8"))
    results = [(case, *accepts(case)) for case in cases]
    bad = [r for r in results if not r[0]["sound"]]
    seen = [r for r in bad if not r[0]["kind"].startswith("blind")]
    good = [r for r in results if r[0]["sound"]]
    lines = ["# 评测结果", "",
             "由 `evaluation/run_eval.py` 生成。分数来自真实训练，问题是人为埋入的，"
             "**不是收集来的真实翻车案例**。", "",
             f"共 {len(cases)} 个案例：{len(good)} 个结论可靠，{len(bad)} 个有问题，"
             f"其中 {len(bad) - len(seen)} 个的问题不在记录里，工具理应看不到。", "",
             "| 做法 | 抓出问题 | 不含看不到的 | 误拦可靠结论 |", "|---|---|---|---|"]
    for i, name in enumerate(METHODS):
        caught = [sum(not r[1][i] for r in group) for group in (bad, seen, good)]
        lines.append(f"| {name} | {caught[0]}/{len(bad)} | {caught[1]}/{len(seen)} "
                     f"| {caught[2]}/{len(good)} |")
    lines += ["", "## 按问题类型", "", "| 类型 | " + " | ".join(METHODS) + " |", "|---|---|---|---|"]
    for kind in dict.fromkeys(r[0]["kind"] for r in bad):
        group = [r for r in bad if r[0]["kind"] == kind]
        lines.append(f"| {kind} | " + " | ".join(
            f"{sum(not r[1][i] for r in group)}/{len(group)}" for i in range(3)) + " |")
    wrong = [r for r in results if r[1][2] != r[0]["sound"]]
    lines += ["", "## 工具判错的案例", ""]
    lines += [f"- `{case['id']}`（{case['claim']}，{case['data']}）："
              f"{report.verdict}。{report.comparisons[0].reason}"
              for case, _, report in wrong] or ["无"]
    text = "\n".join(lines) + "\n"
    (HERE / "RESULTS.md").write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
