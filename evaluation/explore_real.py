"""真实模型、真实数据：智能体改代码，比较两种留下规则，再用它没见过的大量数据判断真假。收费。

第一次先准备数据：uv run --locked --extra demo python evaluation/explore_real.py data
跑一组：            uv run --locked --extra demo python evaluation/explore_real.py run covtype 0
汇总：              uv run --locked --extra demo python evaluation/explore_real.py table
数据集：Covertype（CC BY 4.0）和 California Housing，由 scikit-learn 下载，不放进仓库。
"""

import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from statistics import mean

from explore_sim import MemoryJournal

from research_loop.check import interval
from research_loop.explore import KEPT, Lab, code_id, deepseek_propose, explore, load_plan, overview, run_once

HERE = Path(__file__).parent
RUNS = HERE / "explore_runs"
IDEAS, TRUTH_SEEDS = 8, 40
TASKS = {
    "covtype": ("提高森林植被类型的分类准确率", "accuracy", False,
                "x 有 54 列：前 10 列是海拔、坡度、距离等连续量，后 44 列是荒野区和土壤类型的 0/1 编码。y 是 1 到 7 的类别。"),
    "housing": ("降低加州街区房价中位数的预测误差", "mae", True,
                "x 有 8 列：收入中位数、房龄、平均房间数、平均卧室数、人口、平均住户人数、纬度、经度。y 的单位是十万美元。")}


def download():
    import numpy as np
    from sklearn.datasets import fetch_california_housing, fetch_covtype
    target = HERE.parent / "data" / "eval"
    target.mkdir(parents=True, exist_ok=True)
    for name, fetch in (("covtype", fetch_covtype), ("housing", fetch_california_housing)):
        x, y = fetch(return_X_y=True)
        np.save(target / f"{name}_x.npy", x.astype("float32"))
        np.save(target / f"{name}_y.npy", y)
        print(name, x.shape)


def make_plan(name, rep):
    data = name.removesuffix("_tuned")  # _tuned 从 first_design/housing-0 留下的代码出发，相当于第二晚接着找
    goal, metric, lower, context = TASKS[data]
    path = HERE / "explore_tasks" / f".plan-{name}-{rep}.json"
    path.write_text(json.dumps({
        "goal": goal, "metric": metric, "lower_is_better": lower, "editable": [f"{name}.py"],
        "context": context + f"训练集 {600} 行。data.npz 里有 x_train、y_train、x_eval。可以用 numpy 和 scikit-learn。",
        "prepare": ["{python}", "task.py", "prepare", data, str(rep), "{split}", "{seed}", "{input}", "{answer}"],
        "run": ["{python}", f"{name}.py", "{input}", "{output}", "{seed}"],
        "score": ["{python}", "task.py", "score", "{answer}", "{output}"],
        "ideas": IDEAS, "timeout": 60, "workers": 7}), encoding="utf-8")
    try:
        return load_plan(path)
    finally:
        path.unlink()


def greedy(plan, original):
    """常见做法：每个想法跑一次，分数涨了就留下。"""
    journal = MemoryJournal()
    journal.rows.append({"id": "start", "stage": "question", "content": {}, "created_at": ""})
    lab, best, history, kept = Lab(plan, journal, "greedy", journal.rows), original, [], []
    score = lab.values((best,), "dev", [0])[0][0][0]
    for _ in range(IDEAS):
        broken = None
        for _ in range(2):
            try:
                idea = deepseek_propose(plan, best, history, broken, lambda call: None)
            except ValueError as error:
                history.append({"想法": "（没有给出可用的改动）", "结果": str(error)[:200]})
                break
            files = best | idea["files"]
            (values,), (rows,) = lab.values((files,), "dev", [0])
            if values[0] is None:
                broken = idea | {"error": rows[0]["error"]}
                continue
            better = values[0] > score
            history.append({"想法": idea["idea"], "结果": "留下" if better else "分数没涨，撤回",
                            "变化": round(values[0] - score, 5)})
            if better:
                kept.append({"idea": idea["idea"], "files": files, "gain": values[0] - score})
                best, score = files, values[0]
            break
    return kept, len(lab.done)


def guarded(plan, original):
    journal = MemoryJournal()
    study = explore(journal, plan, original)
    view = overview(journal, study)
    rows = [r["content"] for r in journal.rows]
    answers, kept, best = {c["index"]: c for c in rows if c.get("kind") == "idea"}, [], original
    for item in view["ideas"]:
        if item["outcome"] == KEPT:
            best = best | answers[item["index"]]["files"]
            kept.append({"idea": item["idea"], "files": best, "gain": item["screen"],
                         "proven": bool(item["proof"] and item["proof"]["proven"])})
    ideas = [{k: item[k] for k in ("idea", "outcome", "screen", "proof", "error")} for item in view["ideas"]]
    return kept, view, ideas


def truth(plan, versions):
    """每个版本在 40 份全新的训练集和考题上的分数。"""
    jobs = [(code_id(v), v, s) for v in versions for s in range(TRUTH_SEEDS)]
    with ThreadPoolExecutor(7) as pool:
        rows = list(pool.map(lambda j: run_once(plan, j[1], "truth", j[2]), jobs))
    out = {}
    for (key, _, _), row in zip(jobs, rows):
        out.setdefault(key, []).append(row["value"])
    return out


def judge(plan, original, kept, scores):
    sign, before, out = -1 if plan["lower_is_better"] else 1, original, []
    for item in kept:
        a, b = scores[code_id(item["files"])], scores[code_id(before)]
        if None in a or None in b:
            verdict, stats = "在新数据上运行失败", None
        else:
            stats = interval([sign * v for v in a], [sign * v for v in b], True)
            verdict = "真改进" if stats[1] > 0 else "反而变差" if stats[2] < 0 else "看不出改进"
        out.append({"idea": item["idea"], "claimed": item["gain"], "true": stats, "verdict": verdict,
                    "proven": item.get("proven"), "files": item["files"]})
        before = item["files"]
    return out


def run(name, rep):
    plan, original = make_plan(name, rep)
    started = time.time()
    loose, loose_runs = greedy(plan, original)
    strict, view, ideas = guarded(plan, original)
    print("选完", round(time.time() - started), "秒，留下", len(loose), len(strict), flush=True)
    versions = {code_id(f): f for f in [original, *(k["files"] for k in loose + strict)]}
    scores = truth(plan, list(versions.values()))
    out = {"task": name, "rep": rep, "metric": plan["metric"], "original": mean(scores[code_id(original)]),
           "greedy": {"runs": loose_runs, "kept": judge(plan, original, loose, scores)},
           "guarded": {"runs": view["runs"], "kept": judge(plan, original, strict, scores), "ideas": ideas,
                       "whole": bool(view["whole"] and view["whole"]["proven"]),
                       "conclusion": view["conclusion"]}}
    for way, kept in (("greedy", loose), ("guarded", strict)):
        # 本项目没有证实整体更好时，建议是不采用，所以最终用的还是原来的代码。
        use = kept and (way == "greedy" or view["conclusion"].get("held"))
        final = scores[code_id(kept[-1]["files"] if use else original)]
        out[way]["final"] = None if None in final else mean(final)
        out[way]["total"] = judge(plan, original, [kept[-1]], scores)[0]["true"] if use else None
    RUNS.mkdir(exist_ok=True)
    (RUNS / f"{name}-{rep}.json").write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    for way in ("greedy", "guarded"):
        print(way, out[way]["runs"], "次；真实", round(out["original"], 4), "→", out[way]["final"],
              [k["verdict"] + ("（单独证实）" if k["proven"] else "") for k in out[way]["kept"]])
    print(out["guarded"]["conclusion"]["text"])
    print("用时", round(time.time() - started), "秒", flush=True)


def table():
    """汇总成 EXPLORE_REAL.md。数字全部从逐组结果里算出来。"""
    runs = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(RUNS.glob("*.json"))]
    kinds = ("真改进", "看不出改进", "反而变差")
    lines = ["| 任务 | 指标 | 原来 | 涨了就留 | 本项目 | 训练次数 | 本项目的建议 |", "|---|---|---|---|---|---|---|"]
    better = {"greedy": 0, "guarded": 0}
    for r in runs:
        sign = -1 if r["metric"] == "mae" else 1
        a, b = r["greedy"]["final"], r["guarded"]["final"]
        if a is not None and b is not None and round(a, 4) != round(b, 4):
            better["guarded" if sign * b > sign * a else "greedy"] += 1
        held = r["guarded"]["conclusion"].get("held")
        cells = [f"{x:.4f}" if x is not None else "运行失败" for x in (r["original"], a, b)]
        lines.append(f"| {r['task']} {r['rep']} | {r['metric']}{'↓' if sign < 0 else '↑'} | {' | '.join(cells)} | "
                     f"{r['greedy']['runs']} 对 {r['guarded']['runs']} | {'采用' if held else '不采用'} |")
    count = {}
    for r in runs:
        for way in ("greedy", "guarded"):
            for k in r[way]["kept"]:
                for name in (way, "proven" if k["proven"] else None):
                    if name:
                        count.setdefault(name, dict.fromkeys(kinds, 0)).setdefault(k["verdict"], 0)
                        count[name][k["verdict"]] += 1
    lines += ["", "| 留下的改动 | 真改进 | 看不出改进 | 反而变差 |", "|---|---|---|---|"]
    for name, label in (("greedy", "涨了就留"), ("guarded", "本项目，先留下的"), ("proven", "本项目，标为单独证实的")):
        c = count.get(name, dict.fromkeys(kinds, 0))
        lines.append(f"| {label} | " + " | ".join(str(c[k]) for k in kinds) + " |")
    text = (HERE / "explore_tasks" / "REPORT.md").read_text(encoding="utf-8")
    (HERE / "EXPLORE_REAL.md").write_text(text.replace("{table}", "\n".join(lines)), encoding="utf-8")
    print("\n".join(lines))
    print("最终成绩更好的组数", better)


if __name__ == "__main__":
    if sys.argv[1] == "data":
        download()
    elif sys.argv[1] == "run":
        run(sys.argv[2], int(sys.argv[3]))
    elif sys.argv[1] == "table":
        table()
