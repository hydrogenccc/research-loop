"""真实模型、真实数据：智能体改代码，比较两种留下规则，再用它没见过的大量数据判断真假。收费。

第一次先准备数据：uv run --locked --extra demo python evaluation/explore_real.py data
跑一组：            uv run --locked --extra demo python evaluation/explore_real.py run covtype 0
汇总：              uv run --locked --extra demo python evaluation/explore_real.py table
数据集：Covertype（CC BY 4.0）、California Housing，以及后来换的 MiniBooNE 和 Superconductivity（CC BY 4.0，来自 OpenML）。
Banking77（CC BY 4.0）和 SQuAD 1.1（CC BY-SA 4.0）从作者发布的地址下载。都不放进仓库。
"""

import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from statistics import mean
from urllib.request import urlretrieve

from explore_sim import MemoryJournal

from research_loop.check import interval
from research_loop.explore import explore
from research_loop.lab import KEPT, Lab
from research_loop.plan import code_id, load_plan
from research_loop.propose import deepseek_propose
from research_loop.runner import run_once
from research_loop.view import overview

HERE = Path(__file__).parent
RUNS = HERE / "explore_runs"
IDEAS, TRUTH_SEEDS = 8, 40
TASKS = {
    "covtype": ("提高森林植被类型的分类准确率", "accuracy", False,
                "x 有 54 列：前 10 列是海拔、坡度、距离等连续量，后 44 列是荒野区和土壤类型的 0/1 编码。y 是 1 到 7 的类别。"),
    "housing": ("降低加州街区房价中位数的预测误差", "mae", True,
                "x 有 8 列：收入中位数、房龄、平均房间数、平均卧室数、人口、平均住户人数、纬度、经度。y 的单位是十万美元。"),
    "miniboone": ("提高粒子事件的二分类准确率", "accuracy", False,
                  "x 有 50 列，都是探测器测到的连续量，-999 表示没有测到。y 是 0 或 1。"),
    "superconduct": ("降低超导材料临界温度的预测误差", "mae", True,
                     "x 有 81 列，是由化学式算出的元素性质统计量（均值、加权均值、熵、极差、标准差等）。y 的单位是开尔文。")}
TEXT_TASKS = {  # 第三轮，见 AGENT_TASKS_PLAN.md
    "intent": ("提高客服意图识别的准确率", "accuracy", False,
               "data.json 里有 x_train（600 条英文客户提问）、y_train（意图名，共 77 种）和 x_eval。"
               "把 x_eval 每条的意图名写成数组，存到 pred.json。可以用 numpy 和 scikit-learn。"),
    "retrieval": ("提高检索的 MRR@10：给问题，找出含答案的段落", "mrr", False,
                  "data.json 里有 passages（2067 段英文）、x_train（600 个问题）、y_train（各自正确段落的编号，从 0 开始）和 x_eval。"
                  "为 x_eval 每个问题给出最多 10 个不重复的段落编号，最可能的排最前，写成二维数组，存到 pred.json。"
                  "可以用 numpy、scipy 和 scikit-learn。")}
RAW = {"bank_train.csv": "https://raw.githubusercontent.com/PolyAI-LDN/task-specific-datasets/master/banking_data/train.csv",
       "bank_test.csv": "https://raw.githubusercontent.com/PolyAI-LDN/task-specific-datasets/master/banking_data/test.csv",
       "squad.json": "https://rajpurkar.github.io/SQuAD-explorer/dataset/dev-v1.1.json"}
HOLDOUT = ("miniboone", "superconduct")  # 规则定下来以后才用，见 HOLDOUT_PLAN.md
WAYS = {"greedy": "跑 1 次，涨了就留", "greedy3": "跑 3 次，涨了就留", "guarded": "本项目"}


def download():
    import numpy as np
    from sklearn.datasets import fetch_california_housing, fetch_covtype, fetch_openml
    target = HERE.parent / "data" / "eval"
    target.mkdir(parents=True, exist_ok=True)
    for name, fetch in (("covtype", fetch_covtype), ("housing", fetch_california_housing)):
        x, y = fetch(return_X_y=True)
        np.save(target / f"{name}_x.npy", x.astype("float32"))
        np.save(target / f"{name}_y.npy", y)
        print(name, x.shape)
    (target / "raw").mkdir(exist_ok=True)
    for name, url in RAW.items():
        urlretrieve(url, target / "raw" / name)
        print(name)
    for name, number in (("miniboone", 41150), ("superconduct", 43174)):
        x, y = fetch_openml(data_id=number, as_frame=False, parser="liac-arff", return_X_y=True)
        y = (np.char.lower(y.astype(str)) == "true").astype("int64") if name == "miniboone" else y
        np.save(target / f"{name}_x.npy", x.astype("float32"))
        np.save(target / f"{name}_y.npy", y)
        print(name, x.shape, y.mean())


def make_plan(name, rep):
    data = name.removesuffix("_tuned")  # _tuned 从 first_design/housing-0 留下的代码出发，相当于第二晚接着找
    goal, metric, lower, context = (TASKS | TEXT_TASKS)[data]
    script, scored = ("text_task.py", [data]) if data in TEXT_TASKS else ("task.py", [])
    if data in TASKS:
        context += "训练集 600 行。data.npz 里有 x_train、y_train、x_eval。可以用 numpy 和 scikit-learn。"
    path = HERE / "explore_tasks" / f".plan-{name}-{rep}.json"
    path.write_text(json.dumps({
        "goal": goal, "metric": metric, "lower_is_better": lower, "editable": [f"{name}.py"],
        "context": context,
        "prepare": ["{python}", script, "prepare", data, str(rep), "{split}", "{seed}", "{input}", "{answer}"],
        "run": ["{python}", f"{name}.py", "{input}", "{output}", "{seed}"],
        "score": ["{python}", script, "score", *scored, "{answer}", "{output}"],
        "ideas": IDEAS, "timeout": 60, "workers": 7}), encoding="utf-8")
    try:
        return load_plan(path)
    finally:
        path.unlink()


def greedy(plan, original, seeds=1):
    """常见做法：每个想法跑一次（或几次取平均），分数涨了就留下。"""
    journal = MemoryJournal()
    journal.rows.append({"id": "start", "stage": "question", "content": {}, "created_at": ""})
    lab, best, history, kept = Lab(plan, journal, "greedy", journal.rows), original, [], []
    score = mean(lab.values((best,), "dev", range(seeds))[0][0])
    for _ in range(IDEAS):
        broken = None
        for _ in range(2):
            try:
                idea = deepseek_propose(plan, best, history, broken, lambda call: None)
            except ValueError as error:
                history.append({"想法": "（没有给出可用的改动）", "结果": str(error)[:200]})
                break
            files = best | idea["files"]
            (values,), (rows,) = lab.values((files,), "dev", range(seeds))
            if None in values:
                broken = idea | {"error": next(r["error"] for r in rows if r["status"] != "ok")}
                continue
            value = mean(values)
            better = value > score
            history.append({"想法": idea["idea"], "结果": "留下" if better else "分数没涨，撤回",
                            "变化": round(value - score, 5)})
            if better:
                kept.append({"idea": idea["idea"], "files": files, "gain": value - score})
                best, score = files, value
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
    loose, runs = {}, {}
    for way, seeds in (("greedy", 1), ("greedy3", 3)):
        if way == "greedy" or name in (*HOLDOUT, *TEXT_TASKS):
            loose[way], runs[way] = greedy(plan, original, seeds)
    strict, view, ideas = guarded(plan, original)
    kept_by = loose | {"guarded": strict}
    print("选完", round(time.time() - started), "秒，留下", [len(k) for k in kept_by.values()], flush=True)
    versions = {code_id(f): f for f in [original, *(k["files"] for kept in kept_by.values() for k in kept)]}
    scores = truth(plan, list(versions.values()))
    out = {"task": name, "rep": rep, "metric": plan["metric"], "original": mean(scores[code_id(original)]),
           **{way: {"runs": runs[way], "kept": judge(plan, original, loose[way], scores)} for way in loose},
           "guarded": {"runs": view["runs"], "kept": judge(plan, original, strict, scores), "ideas": ideas,
                       "whole": bool(view["whole"] and view["whole"]["proven"]),
                       "conclusion": view["conclusion"]}}
    for way, kept in kept_by.items():
        # 本项目没有证实整体更好时，建议是不采用，所以最终用的还是原来的代码。
        use = kept and (way != "guarded" or view["conclusion"].get("held"))
        final = scores[code_id(kept[-1]["files"] if use else original)]
        out[way]["final"] = None if None in final else mean(final)
        out[way]["total"] = judge(plan, original, [kept[-1]], scores)[0]["true"] if use else None
    RUNS.mkdir(exist_ok=True)
    (RUNS / f"{name}-{rep}.json").write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    for way in kept_by:
        print(way, out[way]["runs"], "次；真实", round(out["original"], 4), "→", out[way]["final"],
              [k["verdict"] + ("（单独证实）" if k["proven"] else "") for k in out[way]["kept"]])
    print(out["guarded"]["conclusion"]["text"])
    print("用时", round(time.time() - started), "秒", flush=True)


def table():
    """两份报告的数字全部从逐组结果里算出来。"""
    runs = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(RUNS.glob("*.json"))]
    for report, chosen in (("EXPLORE_REAL", [r for r in runs if r["task"].removesuffix("_tuned") in ("covtype", "housing")]),
                           ("EXPLORE_AGENT", [r for r in runs if r["task"] in TEXT_TASKS]),
                           ("EXPLORE_HOLDOUT", [r for r in runs if r["task"] in HOLDOUT])):
        template = HERE / "explore_tasks" / f"{report}.md"
        if chosen and template.exists():
            text = "\n".join(summary(chosen))
            (HERE / f"{report}.md").write_text(template.read_text(encoding="utf-8").replace("{table}", text),
                                               encoding="utf-8")
            print(report, text, sep="\n")


def summary(runs):
    ways = [w for w in WAYS if w in runs[0]]
    lines = ["| 任务 | 指标 | 原来 | " + " | ".join(WAYS[w] for w in ways) + " | 训练次数 | 本项目的建议 |",
             "|---" * (5 + len(ways)) + "|"]
    for r in runs:
        cells = [f"{x:.4f}" if x is not None else "运行失败" for x in (r["original"], *(r[w]["final"] for w in ways))]
        lines.append(f"| {r['task']} {r['rep']} | {r['metric']}{'↓' if r['metric'] == 'mae' else '↑'} | "
                     f"{' | '.join(cells)} | {'、'.join(str(r[w]['runs']) for w in ways)} | "
                     f"{'采用' if r['guarded']['conclusion'].get('held') else '不采用'} |")
    kinds = ["真改进", "看不出改进", "反而变差"]
    groups = {WAYS[w]: [k for r in runs for k in r[w]["kept"]] for w in ways}
    groups["本项目，先留下的"] = kept = groups.pop("本项目")
    groups["本项目，标为单独证实的"] = [k for k in kept if k["proven"]]
    if any(k["verdict"] not in kinds for items in groups.values() for k in items):
        kinds.append("在新数据上运行失败")
    lines += ["", "| 留下的改动 | " + " | ".join(kinds) + " |", "|---" * (1 + len(kinds)) + "|"]
    for label, items in groups.items():
        lines.append(f"| {label} | " + " | ".join(str(sum(k["verdict"] == x for k in items)) for x in kinds) + " |")
    return lines


if __name__ == "__main__":
    if sys.argv[1] == "data":
        download()
    elif sys.argv[1] == "run":
        run(sys.argv[2], int(sys.argv[3]))
    elif sys.argv[1] == "table":
        table()
