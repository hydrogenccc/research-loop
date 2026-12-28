"""让 DeepSeek 反复改一个智能体，照常见的“涨了就留”提交到 Git；再逐个复验这些提交；最后用另一批题核对。收费。

做法和判据见 AGENT_LOOPS_PLAN.md。数据放在 data/eval/raw，不进仓库：
  bank_train.csv、bank_test.csv：Banking77（CC BY 4.0），地址见 explore_real.py
  dev_20240627/dev.json、bird_db/*.sqlite：BIRD 开发集（CC BY-SA 4.0），https://bird-bench.github.io

跑一组：uv run --locked python evaluation/agent_loops.py run intent 0
汇总：  uv run --locked python evaluation/agent_loops.py table
"""

import json
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

from research_loop.explore import Lab, _search, code_id, deepseek_propose, explore, load_plan, overview, read_commits
from research_loop.campaign import Artifact, Stage
from research_loop.journal import Journal

HERE = Path(__file__).resolve().parent
WORK, RUNS = HERE.parent / "data" / "eval" / "agent_loops", HERE / "agent_runs"
PRICES = {"input": 1, "cached": 0.02, "output": 4}  # deepseek-flash 半价时段，元/百万 token
IDEAS = 12
TASKS = {
    "intent": {
        "goal": "提高客服意图识别的准确率",
        "context": "agent.py 里的 answer(text, labels, examples, ask) 判断一条英文客户提问属于 77 种意图里的哪一种，返回意图名，"
                   "要和 labels 里的写法完全一样。examples 是 400 条带答案的提问。ask(提示词, **选项) 返回模型的回答，"
                   "默认 temperature 为 0。平均每条最多问 2 次模型，每次回答最多 60 个 token。只用 Python 标准库。",
        "longest": 60, "test_seeds": 12, "truth": 10},
    "sql": {
        "goal": "提高问数智能体的准确率：把英文问题变成 SQL，查出正确的结果",
        "context": "agent.py 里的 answer(question, hint, tables, ask, query) 返回一条 SQLite 查询。question 是问题，hint 是业务说明，"
                   "tables 是各表的列名。ask(提示词, **选项) 返回模型的回答，默认 temperature 为 0。query(sql) 在只读数据库上执行，"
                   "返回最多 1000 行，出错时抛异常。查出来的行和标准答案完全一样才算对，不看先后。"
                   "平均每题最多问 2 次模型，每次回答最多 200 个 token。只用 Python 标准库。",
        "longest": 200, "test_seeds": 12, "truth": 12}}


def make_plan(task, folder):
    for name in ("agent.py", "loop.py", "task.py"):
        shutil.copyfile(HERE / "agent_tasks" / task / name, folder / name)
    shutil.copyfile(HERE / "agent_tasks" / "ask.py", folder / "ask.py")
    spec = TASKS[task]
    (folder / "plan.json").write_text(json.dumps({
        "goal": spec["goal"], "metric": "accuracy", "context": spec["context"],
        "editable": ["agent.py"], "readable": ["loop.py", "ask.py"],
        "prepare": ["{python}", "task.py", "prepare", "{split}", "{seed}", "{input}", "{answer}"],
        "run": ["{python}", "loop.py", "{input}", "{output}", "{seed}"],
        "score": ["{python}", "task.py", "score", "{answer}", "{output}"],
        "model": {"name": "deepseek-flash", "calls": 100, "prices": PRICES,
                  "options": {"thinking": {"type": "disabled"}, "max_tokens": spec["longest"]}},
        "by_item": True, "ideas": IDEAS, "screen_seeds": 1, "test_seeds": spec["test_seeds"], "timeout": 240, "workers": 6,
    }, ensure_ascii=False, indent=1), encoding="utf-8")
    return load_plan(folder / "plan.json")


def new_lab(journal, plan, files, name, tell):
    journal.create_campaign(name, name, time.strftime("%Y-%m-%dT%H:%M:%S"))
    first = Artifact.create(name, Stage.QUESTION, {"explore": plan, "files": files, "isolated": True})
    journal.append_artifact(first)
    return Lab(plan, journal, name, journal.list_artifacts(name), True, tell)


def paid(folder):
    """这组真正付了多少钱：重复的提问只问过一次，按问过的算。"""
    with sqlite3.connect(folder / "loop-answers.sqlite3") as db:
        usage = [json.loads(r[0])["usage"] for r in db.execute("SELECT reply FROM answers")]
    cached = sum(u.get("prompt_cache_hit_tokens", 0) for u in usage)
    return {"calls": len(usage), "yuan": round((
        (sum(u["prompt_tokens"] for u in usage) - cached) * PRICES["input"] + cached * PRICES["cached"]
        + sum(u["completion_tokens"] for u in usage) * PRICES["output"]) / 1e6, 3)}


def run(task, rep, tell=print):
    folder, target = WORK / f"{task}-{rep}", RUNS / f"{task}-{rep}.json"
    if folder.exists() or target.exists():
        sys.exit(f"{task} {rep} 已经跑过或跑到一半")
    folder.mkdir(parents=True)
    plan, files = make_plan(task, folder)
    journal = Journal(folder / "loop.sqlite3")

    def git(*args):
        subprocess.run(["git", "-C", folder, "-c", "user.name=loop", "-c", "user.email=loop@example.com", *args], check=True,
                       capture_output=True)
    (folder / ".gitignore").write_text("*.sqlite3\n", encoding="utf-8")
    git("init", "-b", "main")
    git("add", ".")
    git("commit", "-m", "原来的智能体")
    git("switch", "-c", "agent")
    lab = new_lab(journal, plan, files, "search", tell)  # 同样的 50 道开发题，每个想法跑一次，涨了就留
    chain = _search(lab, files, deepseek_propose)
    ideas = overview(journal, "search")["ideas"]
    kept = [i for i in ideas if i["outcome"] == "先留下"]
    for item, version in zip(kept, chain[1:], strict=True):
        (folder / "agent.py").write_text(version["agent.py"], encoding="utf-8")
        git("commit", "-am", item["idea"][:200])
    record = {"task": task, "rep": rep, "ideas": [{k: i[k] for k in ("idea", "outcome", "screen", "error", "diff")} for i in ideas],
              "dev": [lab.done[code_id(v), "dev", 0]["value"] for v in chain], "chain": chain}
    if kept:
        original, commits = read_commits(plan, "main..agent")
        study = explore(journal, plan, original, tell=tell, commits=commits)
        view = overview(journal, study)
        record |= {"audit": {"whole": view["whole"], "steps": [i["proof"] for i in view["ideas"]], "text": view["conclusion"]["text"],
                             "runs": view["runs"], "costs": [view["cost"], *(i["cost"] for i in view["ideas"])]}}
        truth = new_lab(journal, plan, files, "truth", tell)
        _, rows = truth.values(chain, "truth", range(TASKS[task]["truth"]))
        record["truth"] = [{k: v for r in line for k, v in (r.get("items") or {}).items()} for line in rows]
        record["truth_failed"] = [sum(r["status"] != "ok" for r in line) for line in rows]
    record["paid"] = paid(folder)
    RUNS.mkdir(exist_ok=True)
    target.write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")
    tell(json.dumps({k: record.get(k) for k in ("dev", "paid")}, ensure_ascii=False))


if __name__ == "__main__":
    {"run": lambda task, rep: run(task, int(rep))}[sys.argv[1]](*sys.argv[2:])
