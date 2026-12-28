"""让 DeepSeek 反复改一个程序，照常见的“涨了就留”提交到 Git；再逐个复验这些提交；最后用另一批题核对。收费。

做法和判据见 AGENT_LOOPS_PLAN.md。数据放在 data/eval/raw，不进仓库：
  bank_train.csv、bank_test.csv：Banking77，地址见 explore_real.py
  dev_20240627/dev.json、bird_db/*.sqlite：BIRD 开发集里 8 个较小的数据库，https://bird-bench.github.io

跑一组：uv run --locked python evaluation/agent_loops.py run intent 1
汇总：  uv run --locked python evaluation/agent_loops.py table
"""

import json
import math
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from statistics import mean, pstdev

from research_loop.campaign import Artifact, Stage
from research_loop.explore import (BETTER, BROKEN, KEPT, UNSURE, WORSE, Lab, _search, code_id, deepseek_propose, diff_text, explore,
                                   load_plan, overview, read_commits)
from research_loop.gate import price
from research_loop.journal import Journal

HERE = Path(__file__).resolve().parent
WORK, RUNS, TASK_FILES = HERE.parent / "data" / "eval" / "agent_loops", HERE / "agent_runs", HERE / "agent_tasks"
PRICES = {"input": 1, "cached": 0.02, "output": 4}  # deepseek-flash 半价时段，元/百万 token
IDEAS = 12
GROUPS = [("search", 1), ("search", 2), ("search", 3), ("search", 4), ("intent", 1), ("sql", 1)]
TASKS = {
    "search": {
        "title": "检索",
        "goal": "从答过的客户提问里，找出和新提问说的是同一件事的那一条",
        "context": "agent.py 里的 Search 先收到 1000 条答过的英文提问（history），再对每条新提问返回最像的那条的位置。"
                   "找到的和新提问意图相同才算对，一共有 77 种意图，程序看不到意图。只用 Python 标准库。",
        "test_seeds": 12, "lean_seeds": 5, "truth": 10},
    "intent": {
        "title": "意图识别",
        "goal": "提高客服意图识别的准确率",
        "context": "agent.py 里的 answer(text, labels, examples, ask) 判断一条英文客户提问属于 77 种意图里的哪一种，返回意图名，"
                   "要和 labels 里的写法完全一样。examples 是 400 条带答案的提问。ask(提示词, **选项) 返回模型的回答，"
                   "默认 temperature 为 0。平均每条最多问 2 次模型，每次回答最多 60 个 token。只用 Python 标准库。",
        "longest": 60, "most": 3.5, "test_seeds": 12, "lean_seeds": 5, "truth": 6},
    "sql": {
        "title": "问数",
        "goal": "提高问数智能体的准确率：把英文问题变成 SQL，查出正确的结果",
        "context": "agent.py 里的 answer(question, hint, tables, ask, query) 返回一条 SQLite 查询。question 是问题，hint 是业务说明，"
                   "tables 是各表的列名。ask(提示词, **选项) 返回模型的回答，默认 temperature 为 0。query(sql) 在只读数据库上执行，"
                   "返回最多 1000 行，出错时抛异常。查出来的行和标准答案完全一样才算对，不看先后。"
                   "平均每题最多问 2 次模型，每次回答最多 200 个 token。只用 Python 标准库。",
        "longest": 200, "most": 4.5, "test_seeds": 10, "lean_seeds": 5, "truth": 5}}


def make_plan(task, rep, folder):
    spec, readable = TASKS[task], ["loop.py"]
    for name in ("agent.py", "loop.py", "task.py"):
        shutil.copyfile(TASK_FILES / task / name, folder / name)
    model = {}
    if "longest" in spec:
        shutil.copyfile(TASK_FILES / "ask.py", folder / "ask.py")
        readable.append("ask.py")
        model = {"name": "deepseek-flash", "calls": 100, "prices": PRICES,
                 "options": {"thinking": {"type": "disabled"}, "max_tokens": spec["longest"]}}
    (folder / "plan.json").write_text(json.dumps({
        "goal": spec["goal"], "metric": "accuracy", "context": spec["context"], "editable": ["agent.py"], "readable": readable,
        "prepare": ["{python}", "task.py", "prepare", str(rep), "{split}", "{seed}", "{input}", "{answer}"],
        "run": ["{python}", "loop.py", "{input}", "{output}", "{seed}"],
        "score": ["{python}", "task.py", "score", "{answer}", "{output}"], "model": model,
        "by_item": True, "ideas": IDEAS, "screen_seeds": 1, "test_seeds": spec["test_seeds"],
        "lean_seeds": spec["lean_seeds"], "timeout": 240 if model else 60, "workers": 6 if model else 4,
    }, ensure_ascii=False, indent=1), encoding="utf-8")
    return load_plan(folder / "plan.json")


def capped(plan, task, folder):
    """这组还能花多少钱。花完就停下报错，不会悄悄少答题。"""
    if not plan["model"]:
        return plan
    return plan | {"model": plan["model"] | {"budget": TASKS[task]["most"] - paid(folder)["yuan"]}}


def new_lab(journal, plan, files, name, tell):
    journal.create_campaign(name, name, time.strftime("%Y-%m-%dT%H:%M:%S"))
    first = Artifact.create(name, Stage.QUESTION, {"explore": plan, "files": files, "isolated": True})
    journal.append_artifact(first)
    return Lab(plan, journal, name, journal.list_artifacts(name), True, tell)


def paid(folder):
    """答题真正付了多少钱：重复的提问只问过一次，按问过的算。"""
    if not (folder / "loop-answers.sqlite3").exists():
        return {"calls": 0, "yuan": 0}
    with sqlite3.connect(folder / "loop-answers.sqlite3") as db:
        usage = [json.loads(r[0])["usage"] for r in db.execute("SELECT reply FROM answers")]
    total = {"input": sum(u["prompt_tokens"] for u in usage), "output": sum(u["completion_tokens"] for u in usage),
             "cached": sum(u.get("prompt_cache_hit_tokens", 0) for u in usage)}
    return {"calls": len(usage), "yuan": round(price(PRICES, total), 3)}


def run(task, rep, tell=print):
    folder, target = WORK / f"{task}-{rep}", RUNS / f"{task}-{rep}.json"
    if folder.exists() or target.exists():
        sys.exit(f"{task} {rep} 已经跑过或跑到一半")
    folder.mkdir(parents=True)
    plan, files = make_plan(task, rep, folder)
    journal, began = Journal(folder / "loop.sqlite3"), time.strftime("%Y-%m-%d %H:%M %z")

    def git(*args):
        subprocess.run(["git", "-C", folder, "-c", "user.name=loop", "-c", "user.email=loop@example.com", *args], check=True,
                       capture_output=True)
    (folder / ".gitignore").write_text("*.sqlite3\n", encoding="utf-8")
    git("init", "-b", "main")
    git("add", ".")
    git("commit", "-m", "原来的程序")
    git("switch", "-c", "agent")
    lab = new_lab(journal, capped(plan, task, folder), files, "search", tell)  # 每个想法答同样的开发题，涨了就留
    chain = _search(lab, files, deepseek_propose)
    ideas = overview(journal, "search")["ideas"]
    kept = [i for i in ideas if i["outcome"] == KEPT]
    for item, version in zip(kept, chain[1:], strict=True):
        (folder / "agent.py").write_text(version["agent.py"], encoding="utf-8")
        git("commit", "-am", item["idea"][:200])
    record = {"task": task, "rep": rep, "began": began,
              "ideas": [{k: i[k] for k in ("idea", "outcome", "screen", "error", "diff")} for i in ideas],
              "dev": [lab.done[code_id(v), "dev", 0]["value"] for v in chain], "chain": [v["agent.py"] for v in chain]}
    if kept:
        original, commits = read_commits(plan, "main..agent")
        study = explore(journal, capped(plan, task, folder), original, tell=tell, commits=commits, untangle=True)
        view = overview(journal, study)
        lean = next((r["content"] for r in journal.list_artifacts(study) if r["content"].get("key") == "lean"), None)
        lean = lean["files"] if lean and lean["gone"] else None
        truth = new_lab(journal, capped(plan, task, folder), files, "truth", tell)
        versions = chain + [lean] * bool(lean)  # 有精简版就放在最后
        _, rows = truth.values(versions, "truth", range(TASKS[task]["truth"]))
        record |= {"audit": {"text": view["conclusion"]["text"], "runs": view["runs"], "whole": view["whole"],
                             "steps": [i["proof"] for i in view["ideas"]], "lean": view["lean"]},
                   "lean": lean and lean["agent.py"],
                   "truth": [{k: v for r in line for k, v in (r.get("items") or {}).items()} for line in rows],
                   "truth_failed": [sum(r["status"] != "ok" for r in line) for line in rows],
                   "truth_used": [{k: sum(r["model"][k] for r in line) for k in ("calls", "input", "cached", "output")}
                                  for line in rows] if plan["model"] else None}
    calls = [c for item in journal.list_campaigns() for r in journal.list_artifacts(item["id"]) for c in r["content"].get("calls", [])]
    record["proposing"] = {"calls": len(calls), "input": sum(c["input_tokens"] for c in calls),
                           "output": sum(c["output_tokens"] for c in calls)}
    record["paid"] = paid(folder)
    RUNS.mkdir(exist_ok=True)
    target.write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")
    tell(json.dumps({"dev": record["dev"], "truth": [round(mean(t.values()), 3) for t in record.get("truth", [])],
                     "paid": record["paid"]}, ensure_ascii=False))


# ---------- 汇总 ----------

def gap(old, new):
    """两版在同一批核对题上的差距和普通的 95% 区间。核对只看一次，不用更严的区间。"""
    diffs = [new[k] - old[k] for k in old]
    center, half = mean(diffs), 1.96 * pstdev(diffs) / math.sqrt(len(diffs))
    return center, center - half, center + half


def points(found):
    return "{:+.1f}（{:+.1f} 至 {:+.1f}）".format(*(100 * x for x in found))


def longer(old, new):
    """多了几行代码。"""
    return len(new.splitlines()) - len(old.splitlines())


def wrong(verdict, found):
    return verdict == BETTER and found[0] <= 0 or verdict == WORSE and found[0] >= 0


def table():
    records = [json.loads((RUNS / f"{task}-{rep}.json").read_text(encoding="utf-8")) for task, rep in GROUPS]
    main, lean, steps = [], [], []
    count, mistakes, missed, claimed, real = dict.fromkeys((BETTER, WORSE, UNSURE, BROKEN), 0), 0, 0, [], []
    for r in records:
        name = f"{TASKS[r['task']]['title']} {r['rep']}"
        if "truth" not in r:
            main.append(f"| {name} | 0 | | | | |")
            continue
        truth, chain = r["truth"], r["chain"]
        last = len(chain) - 1
        found = [gap(a, b) for a, b in zip(truth[:last], truth[1:])]
        said = [s["verdict"] for s in r["audit"]["steps"]]
        bad = sum(map(wrong, said, found))
        mistakes += bad
        missed += sum(s == UNSURE and f[1] > 0 for s, f in zip(said, found))
        for s in said:
            count[s] += 1
        whole = gap(truth[0], truth[last])
        claimed.append(r["dev"][-1] - r["dev"][0])
        real.append(whole[0])
        main.append(f"| {name} | {last} | {100 * claimed[-1]:+.1f} | {points(whole)} | "
                    + " / ".join(str(said.count(v)) for v in (BETTER, WORSE, UNSURE, BROKEN)) + f" | {bad} |")
        for i, (step, f) in enumerate(zip(r["audit"]["steps"], found), 1):
            idea = [x for x in r["ideas"] if x["outcome"] == KEPT][i - 1]
            look = step["looks"][-1] if step["looks"] else None
            text = idea["idea"].replace("|", "/").replace("\n", " ")
            steps.append(f"| {name} | {text[:90]}{'…' if len(text) > 90 else ''} | {100 * idea['screen']:+.1f} | "
                         f"{step['verdict']}{'' if look is None else '：' + points([look[k] for k in ('diff', 'low', 'high')])} | {points(f)} |")
        scores = [mean(truth[i].values()) for i in (0, last)]
        cost = [price(PRICES, u) / len(truth[0]) * 1000 for u in r["truth_used"]] if r["truth_used"] else None
        if r["lean"]:
            split = len(r["audit"]["lean"]["by_model"])
            lean.append(f"| {name} | {last} → {last - len(r['audit']['lean']['gone'])}{f'（{split} 个由模型拆）' if split else ''} | {longer(chain[0], chain[-1]):+d} → {longer(chain[0], r['lean']):+d} | "
                        f"{100 * scores[0]:.1f} / {100 * scores[1]:.1f} / {100 * mean(truth[-1].values()):.1f} | {points(gap(truth[last], truth[-1]))} | "
                        + (f"{cost[0]:.2f} / {cost[last]:.2f} / {cost[-1]:.2f}" if cost else "不问模型") + " |")
        else:
            lean.append(f"| {name} | 没有精简版 | | {100 * scores[0]:.1f} / {100 * scores[1]:.1f} / | | "
                        + (f"{cost[0]:.2f} / {cost[last]:.2f} /" if cost else "不问模型") + " |")
    asking = sum(price(PRICES, r["proposing"] | {"cached": 0}) for r in records)
    lines = ["# 真实对照：AI 改出来的提交，有几个真有用", "",
             "由 `evaluation/agent_loops.py` 生成。做法和判据在开跑前[登记](AGENT_LOOPS_PLAN.md)，"
             f"{len(records)} 组全部公布，每组的提交、每一版代码和逐题得分在 `agent_runs/`。", "",
             f"DeepSeek 每组提 {IDEAS} 个想法，开发题上涨了就提交。之后用没见过的题逐个复验，再用另一批没用过的题核对。成绩和差距的单位都是百分点。", "",
             "| 组 | 留下的提交 | 开发题上看起来涨了 | 核对题上实际涨了（95% 区间） | 复验：真有用 / 变差了 / 看不出 / 运行失败 | 标错 |",
             "|---|---|---|---|---|---|", *main, "",
             f"合计 {sum(count.values())} 个提交：{count[BETTER]} 个真有用，{count[WORSE]} 个变差了，{count[UNSURE]} 个看不出，"
             f"{count[BROKEN]} 个运行失败；标错 {mistakes} 个。“看不出”的里面有 {missed} 个在核对题上其实有改进。"
             f"平均每组看起来涨了 {100 * mean(claimed):.1f}，实际涨了 {100 * mean(real):.1f}。" if claimed else "", "",
             "## 只留真有用的提交", "",
             "| 组 | 提交数：全部 → 精简 | 多写的代码行 | 核对题成绩：原来 / 全部 / 精简 | 精简减全部（95% 区间） | 每千题费用（元）：原来 / 全部 / 精简 |",
             "|---|---|---|---|---|---|", *lean, "",
             "## 每个提交", "",
             "| 组 | 提交说明（DeepSeek 写的） | 开发题 | 复验 | 核对题 |", "|---|---|---|---|---|", *steps, "",
             f"花费按半价时段的单价算：答题 {sum(r['paid']['calls'] for r in records)} 次提问，{sum(r['paid']['yuan'] for r in records):.2f} 元；"
             f"提想法和拆改动 {sum(r['proposing']['calls'] for r in records)} 次，约 {asking:.2f} 元。", ""]
    said = TASK_FILES / "CONCLUSIONS.md"
    text = "\n".join(lines) + ("\n" + said.read_text(encoding="utf-8") if said.exists() else "")
    (HERE / "AGENT_LOOPS.md").write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    {"run": lambda task, rep: run(task, int(rep)), "table": table}[sys.argv[1]](*sys.argv[2:])
