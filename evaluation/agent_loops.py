"""让 DeepSeek 反复改一个程序，照常见的“涨了就留”提交到 Git；再逐个复验这些提交；最后用另一批题核对。收费。

做法和判据见 AGENT_LOOPS_PLAN.md。数据放在 data/eval，不进仓库：
  raw/bank_train.csv、raw/bank_test.csv：Banking77，地址见 explore_real.py
  raw/dev_20240627/dev.json、raw/bird_db/*.sqlite：BIRD 开发集里 8 个较小的数据库，https://bird-bench.github.io
  wixqa/：WixQA，MIT 许可证，https://huggingface.co/datasets/Wix/WixQA 的 d662dc42 版
RAG 检索还要先在本机开一个向量服务。模型文件来自 https://huggingface.co/CompendiumLabs/bge-small-en-v1.5-gguf ：
  llama-server -m bge-small-en-v1.5-f16.gguf --embedding --pooling cls -c 8192 -b 8192 -ub 8192 -np 16 --port 8813

跑一组：uv run --locked python evaluation/agent_loops.py run intent 1    # rag 要用 numpy，在 uv run 后面加 --with numpy==2.6.0
中断了就把同一条命令再跑一遍，跑过的不重来。
汇总：  uv run --locked python evaluation/agent_loops.py table
"""

import json
import math
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from statistics import mean, pstdev

from research_loop.campaign import Artifact, Stage
from research_loop.commits import read_commits
from research_loop.evidence import EARLY, bounds
from research_loop.explore import explore
from research_loop.gate import price
from research_loop.journal import Journal
from research_loop.lab import BETTER, BROKEN, ERROR_RATE, KEPT, UNSURE, WORSE, Lab
from research_loop.plan import code_id, load_plan
from research_loop.propose import deepseek_propose
from research_loop.search import search
from research_loop.view import overview

HERE = Path(__file__).resolve().parent
WORK, RUNS, TASK_FILES = HERE.parent / "data" / "eval" / "agent_loops", HERE / "agent_runs", HERE / "agent_tasks"
PRICES = {"input": 1, "cached": 0.02, "output": 4}  # deepseek-flash 半价时段，元/百万 token
IDEAS = 12
# 第一批用的检验随时可看；第二批多留了一次到最后，见 AGENT_LOOPS_PLAN.md
FIRST = [("search", 1), ("search", 2), ("search", 3), ("search", 4), ("intent", 1), ("sql", 1)]
SECOND = [("search", 5), ("search", 6), ("search", 7), ("search", 8), ("search", 9), ("search", 10), ("intent", 2), ("sql", 2)]
THIRD = [("rag", 1), ("rag", 2), ("rag", 3), ("rag", 4)]
GROUPS = FIRST + SECOND + THIRD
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
        "longest": 60, "most": 2.5, "test_seeds": 12, "lean_seeds": 5, "truth": 6},
    "sql": {
        "title": "问数",
        "goal": "提高问数智能体的准确率：把英文问题变成 SQL，查出正确的结果",
        "context": "agent.py 里的 answer(question, hint, tables, ask, query) 返回一条 SQLite 查询。question 是问题，hint 是业务说明，"
                   "tables 是各表的列名。ask(提示词, **选项) 返回模型的回答，默认 temperature 为 0。query(sql) 在只读数据库上执行，"
                   "返回最多 1000 行，出错时抛异常。查出来的行和标准答案完全一样才算对，不看先后。"
                   "平均每题最多问 2 次模型，每次回答最多 200 个 token。只用 Python 标准库。",
        "longest": 200, "most": 3.5, "test_seeds": 10, "lean_seeds": 5, "truth": 5},
    "rag": {
        "title": "RAG 检索",
        "goal": "从帮助文章的知识库里，找出能回答客户提问的那一篇",
        "context": "rag/ 是检索程序：chunk.py 把文章切成段，store.py 存各段的向量、找最像的段，search.py 里的 Search 先收到整个知识库"
                   "（3003 篇英文帮助文章，每篇有 id、title、text，text 的第一行就是标题），再对每条英文提问返回最可能的那篇文章的 id。"
                   "找到的正是出题用的那一篇才算对。embed.embed(一组文字) 返回 numpy 数组，每行是一个长度为 1 的向量；"
                   "模型是 bge-small-en-v1.5，每段最多 512 个 token，超过会报错。多数文章 4 个字符约合 1 个 token，网址、菜单多的只有 2.5 个；"
                   "整个知识库算一遍约 1 分钟。"
                   "可以用 numpy 和 Python 标准库。",
        "test_seeds": 12, "lean_seeds": 5, "truth": 4}}


def make_plan(task, rep, folder):
    spec, readable, model = TASKS[task], ["loop.py"], {}
    shutil.copytree(TASK_FILES / task, folder, dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__"))
    if task == "rag":
        readable.append("embed.py")
        model = {"embedding": {"name": "bge-small-en-v1.5", "url": "http://127.0.0.1:8813/v1"}}
    if "longest" in spec:
        readable.append("ask.py")
        model = {"name": "deepseek-flash", "calls": 100, "prices": PRICES,
                 "options": {"thinking": {"type": "disabled"}, "max_tokens": spec["longest"]}}
    for name in readable[1:]:
        shutil.copyfile(TASK_FILES / name, folder / name)
    (folder / "plan.json").write_text(json.dumps({
        "goal": spec["goal"], "metric": "accuracy", "context": spec["context"],
        "editable": ["rag" if task == "rag" else "agent.py"], "readable": readable,
        "prepare": ["{python}", "task.py", "prepare", str(rep), "{split}", "{seed}", "{input}", "{answer}"],
        "run": ["{python}", "loop.py", "{input}", "{output}", "{seed}"],
        "score": ["{python}", "task.py", "score", "{answer}", "{output}"], "model": model,
        "by_item": True, "ideas": IDEAS, "screen_seeds": 1, "test_seeds": spec["test_seeds"],
        "lean_seeds": spec["lean_seeds"], "timeout": 900 if task == "rag" else 240 if model else 60,
        "workers": 3 if task == "rag" else 6 if model else 4,
    }, ensure_ascii=False, indent=1), encoding="utf-8")
    return load_plan(folder / "plan.json")


def capped(plan, task, folder):
    """这组还能花多少钱。花完就停下报错，不会悄悄少答题。"""
    if "most" not in TASKS[task]:
        return plan
    return plan | {"model": plan["model"] | {"budget": TASKS[task]["most"] - paid(folder)["yuan"]}}


def lab_named(journal, plan, files, name, tell):
    """中断过的，接着用原来的记录。"""
    if name not in {item["id"] for item in journal.list_campaigns()}:
        journal.create_campaign(name, name, time.strftime("%Y-%m-%dT%H:%M:%S"))
        journal.append_artifact(Artifact.create(name, Stage.QUESTION, {"explore": plan, "files": files, "isolated": True}))
    return Lab(plan, journal, name, journal.list_artifacts(name), True, tell)


def paid(folder):
    """答题真正付了多少钱：重复的提问只问过一次，按问过的算。向量是本机算的，不花钱。"""
    if not (folder / "loop-answers.sqlite3").exists():
        return {"calls": 0, "yuan": 0}
    with sqlite3.connect(folder / "loop-answers.sqlite3") as db:
        usage = [reply["usage"] for r in db.execute("SELECT reply FROM answers") if "usage" in (reply := json.loads(r[0]))]
    total = {"input": sum(u["prompt_tokens"] for u in usage), "output": sum(u["completion_tokens"] for u in usage),
             "cached": sum(u.get("prompt_cache_hit_tokens", 0) for u in usage)}
    return {"calls": len(usage), "yuan": round(price(PRICES, total), 3)}


def without_last_look(journal, study, plan, chain):
    """同样的答题记录，要是错误率全用在随时可看的检验上（第一批的做法），每个提交会怎么标。"""
    items = {(c["code"], c["seed"]): c["row"].get("items") for r in journal.list_artifacts(study) if r["stage"] == Stage.EXECUTION
             for c in [r["content"]] if c["split"] == "test"}
    codes, alpha, said = [code_id(v) for v in chain], ERROR_RATE / (len(chain) if len(chain) > 2 else 1), []
    for old, new in zip(codes, codes[1:]):
        diffs, verdict = [], UNSURE
        for seed in range(plan["test_seeds"]):
            a, b = items.get((new, seed)), items.get((old, seed))
            if not a or not b or verdict != UNSURE:
                break
            diffs += [a[k] - b[k] for k in b]
            _, low, high = bounds(diffs, alpha / EARLY)
            verdict = BETTER if low > 0 else WORSE if high < 0 else UNSURE
        said.append(verdict)
    return said


def as_kept(version):
    """记进结果里的代码：只有一个文件就直接记内容，有好几个就记 {文件名: 内容}。"""
    return version["agent.py"] if version.keys() == {"agent.py"} else version


def run(task, rep, tell=print):
    folder, target = WORK / f"{task}-{rep}", RUNS / f"{task}-{rep}.json"
    if target.exists():
        sys.exit(f"{task} {rep} 已经跑过")

    def git(*args):
        subprocess.run(["git", "-C", folder, "-c", "user.name=loop", "-c", "user.email=loop@example.com", *args], check=True,
                       capture_output=True)
    if folder.exists():  # 上次没跑完。先回到原来的程序，再接着跑
        git("switch", "-f", "main")
    else:
        folder.mkdir(parents=True)
    plan, files = make_plan(task, rep, folder)
    if not (folder / ".git").exists():
        (folder / ".gitignore").write_text("*.sqlite3\nstarts.txt\n", encoding="utf-8")
        git("init", "-b", "main")
        git("add", ".")
        git("commit", "-m", "原来的程序")
    with (folder / "starts.txt").open("a", encoding="utf-8") as note:
        note.write(time.strftime("%Y-%m-%d %H:%M %z\n"))
    journal = Journal(folder / "loop.sqlite3")
    lab = lab_named(journal, capped(plan, task, folder), files, "search", tell)  # 每个想法答同样的开发题，涨了就留
    chain = search(lab, files, deepseek_propose)
    ideas = overview(journal, "search")["ideas"]
    kept = [i for i in ideas if i["outcome"] == KEPT]
    starts = (folder / "starts.txt").read_text(encoding="utf-8").split("\n")[:-1]
    record = {"task": task, "rep": rep, "began": starts[0], **({"went_on": starts[1:]} if starts[1:] else {}),
              "ideas": [{k: i[k] for k in ("idea", "outcome", "screen", "error", "diff")} for i in ideas],
              "dev": [lab.done[code_id(v), "dev", 0]["value"] for v in chain], "chain": [as_kept(v) for v in chain]}
    if kept:
        study = next((item["id"] for item in journal.list_campaigns() if item["id"] not in ("search", "truth")), None)
        if not study:
            git("switch", "-C", "agent", "main")
            for item, version in zip(kept, chain[1:], strict=True):
                for name, text in version.items():
                    (folder / name).write_text(text, encoding="utf-8")
                git("commit", "-am", item["idea"][:200])
            original, commits = read_commits(plan, "main..agent")
            study = explore(journal, capped(plan, task, folder), original, tell=tell, commits=commits, untangle=True)
        elif not overview(journal, study)["conclusion"]:
            explore(journal, study_id=study, tell=tell)
        view = overview(journal, study)
        lean = next((r["content"] for r in journal.list_artifacts(study) if r["content"].get("key") == "lean"), None)
        lean = lean["files"] if lean and lean["gone"] else None
        truth = lab_named(journal, capped(plan, task, folder), files, "truth", tell)
        versions = chain + [lean] * bool(lean)  # 有精简版就放在最后
        _, rows = truth.values(versions, "truth", range(TASKS[task]["truth"]))
        record |= {"audit": {"text": view["conclusion"]["text"], "runs": view["runs"], "whole": view["whole"],
                             "steps": [i["proof"] for i in view["ideas"]], "lean": view["lean"],
                             "without_last_look": without_last_look(journal, study, plan, chain)},
                   "lean": lean and as_kept(lean),
                   "truth": [{k: v for r in line for k, v in (r.get("items") or {}).items()} for line in rows],
                   "truth_failed": [sum(r["status"] != "ok" for r in line) for line in rows],
                   "truth_used": [{k: sum(r["model"][k] for r in line) for k in ("calls", "input", "cached", "output")}
                                  for line in rows] if "name" in plan["model"] else None}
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


def settled(looks):
    """(平均差距, 下限, 上限, 题数)。每次看到的区间同时成立，取它们的交集。"""
    return looks[-1]["diff"], max(x["low"] for x in looks), min(x["high"] for x in looks), looks[-1]["items"]


def points(found):
    return "{:+.1f}（{:+.1f} 至 {:+.1f}）".format(*(100 * x for x in found[:3]))


def short(text):
    return re.split("[，。；：]", text.replace("|", "/").replace("\n", " "))[0]


def longer(old, new):
    """多了几行代码。"""
    old, new = ([one] if isinstance(one, str) else one.values() for one in (old, new))
    return sum(len(text.splitlines()) for text in new) - sum(len(text.splitlines()) for text in old)


def changed(old, new):
    """改了哪几个文件。只有一个文件的程序不用说。"""
    return [] if isinstance(new, str) else [name.rpartition("/")[2] for name in new if new[name] != old[name]]


def read(task, rep):
    """一组的结果，整理成表格和网页都能用的样子。差距都是 0 到 1 的小数。"""
    r = json.loads((RUNS / f"{task}-{rep}.json").read_text(encoding="utf-8"))
    truth, chain, last = r["truth"], r["chain"], len(r["chain"]) - 1
    kept = [i for i in r["ideas"] if i["outcome"] == KEPT]
    steps = [{"title": short(idea["idea"]), "idea": idea["idea"], "patch": idea["diff"], "dev": idea["screen"], "files": changed(*chain[i:i + 2]),
              "verdict": proof["verdict"], "seen": settled(proof["looks"]) if proof["looks"] else None,
              "real": gap(truth[i], truth[i + 1])}
             for i, (idea, proof) in enumerate(zip(kept, r["audit"]["steps"], strict=True))]
    cost = [1000 * price(PRICES, used) / len(truth[0]) for used in r["truth_used"]] if r["truth_used"] else None
    out = {"name": TASKS[task]["title"] + (f" {rep}" if sum(t == task for t, _ in GROUPS) > 1 else ""), "steps": steps,
           "dev": r["dev"], "real": [mean(t.values()) for t in truth[:last + 1]], "whole": gap(truth[0], truth[last]),
           "lines": longer(chain[0], chain[-1]), "cost": cost and [cost[0], cost[last]], "lean": None}
    if r["lean"]:
        lean = r["audit"]["lean"]
        out["lean"] = {"gone": lean["gone"], "by_model": lean["by_model"], "stuck": lean["stuck"], "real": mean(truth[-1].values()),
                       "versus": gap(truth[last], truth[-1]), "lines": longer(chain[0], r["lean"]), "cost": cost and cost[-1]}
    return out, r


def table():
    one_file = report((("第一批", FIRST), ("第二批", SECOND)), "真实对照：AI 改出来的提交，有几个真有用", "AGENT_LOOPS.md", "CONCLUSIONS.md")
    several = report((("第三批", THIRD),), "再验一次：换成多文件的 RAG 检索程序", "AGENT_RAG.md", "CONCLUSIONS_RAG.md")
    # 介绍页里可以点开看的就是这份数据。先放视频里讲的那一组，再放别的 RAG；检索的组最多，除了公开示例用的第 1 组，都排在最后
    done = sorted(one_file + several, key=lambda one: ((one[2]["task"], one[2]["rep"]) != ("rag", 3), one[2]["task"] != "rag", one[2]["task"] == "search" and one[2]["rep"] > 1))
    page, data = HERE.parent / "docs" / "index.html", json.dumps([g for _, g, _ in done], ensure_ascii=False, separators=(",", ":"), default=str).replace("</", "<\\/")
    html = page.read_text(encoding="utf-8")
    start = html.index(">", html.index('<script type="application/json"')) + 1
    page.write_text(html[:start] + data + html[html.index("</script>", start):], encoding="utf-8")


def report(batches, title, file, notes):
    """几批合成一张报告，写进 file，后面接上 notes 里手写的结论。返回跑完的各组。"""
    done, stopped, records, more = [], [], [], len(batches) > 1
    for batch, some in batches:
        for task, rep in some:
            record = json.loads((RUNS / f"{task}-{rep}.json").read_text(encoding="utf-8"))
            records.append(record)
            if "stopped" in record:
                stopped.append((batch, f"{TASKS[task]['title']} {rep}", record))
            else:
                done.append((batch, read(task, rep)[0], record))
    steps = [(batch, g["name"], s) for batch, g, _ in done for s in g["steps"]]

    def wrong(s):
        return s["verdict"] == BETTER and s["real"][0] <= 0 or s["verdict"] == WORSE and s["real"][0] >= 0

    def row(label, some):
        return (f"| {label} | {len(some)} | {100 * mean(s['dev'] for s in some):+.1f} | {100 * mean(s['real'][0] for s in some):+.1f} | "
                f"{sum(s['real'][1] > 0 for s in some)} | {sum(map(wrong, some))} |")
    lines = [f"# {title}", "",
             f"由 `evaluation/agent_loops.py` 生成。{'两批的' if more else ''}做法和判据都在开跑前[登记](AGENT_LOOPS_PLAN.md)，"
             f"{len(done) + len(stopped)} 组全部公布，每组的提交、每一版代码和逐题得分在 `agent_runs/`。", "",
             f"DeepSeek 每组提 {IDEAS} 个想法，开发题上涨了就提交。之后用没见过的题逐个复验，再用另一批没用过的题核对标得对不对。"
             "成绩和差距的单位都是百分点。", "",
             "## 标签靠得住吗", "",
             "| 标签 | 提交数 | 开发题上平均涨了 | 核对题上平均涨了 | 核对题证实有改进 | 标错 |", "|---|---|---|---|---|---|"]
    for verdict in (BETTER, WORSE, UNSURE, BROKEN):
        if any(s["verdict"] == verdict for _, _, s in steps):
            lines.append(row(f"**{verdict}**", [s for _, _, s in steps if s["verdict"] == verdict]))
            lines += [row(f"其中{batch}", [s for b, _, s in steps if s["verdict"] == verdict and b == batch]) for batch, _ in batches if more]
    twice = [(s, old) for batch, g, r in done if batch == "第二批" for s, old in zip(g["steps"], r["audit"]["without_last_look"], strict=True)]
    lines += ["", "“核对题证实有改进”指核对题上普通的 95% 区间整个大于 0。标成“真有用”但核对题上没涨，或者标成“变差了”但核对题上没跌，算标错。", ""]
    if more:
        lines += [f"第二批换了更灵敏的检验。同样的答题记录，按第一批的检验标，真有用是 {sum(old == BETTER for _, old in twice)} 个，"
                  f"按新的是 {sum(s['verdict'] == BETTER for s, _ in twice)} 个；核对题证实有改进的一共 {sum(s['real'][1] > 0 for s, _ in twice)} 个。", ""]
    lines += ["## 每一组", "",
              "| 组 | 留下的提交 | 开发题上看起来涨了 | 核对题上实际涨了（95% 区间） | 真有用 / 变差了 / 看不出 / 运行失败 |", "|---|---|---|---|---|"]
    for batch, _ in batches:
        head = f"{batch}：" if more else ""
        for b, g, _ in done:
            if b == batch:
                found = [s["verdict"] for s in g["steps"]]
                lines.append(f"| {head}{g['name']} | {len(found)} | {100 * (g['dev'][-1] - g['dev'][0]):+.1f} | {points(g['whole'])} | "
                             + " / ".join(str(found.count(v)) for v in (BETTER, WORSE, UNSURE, BROKEN)) + " |")
        lines += [f"| {head}{name} | {len(r['chain']) - 1} | {100 * (r['dev'][-1] - r['dev'][0]):+.1f} | 没有结果 | {r['stopped']} |"
                  for b, name, r in stopped if b == batch]
    lines += ["", "## 只留真有用的提交", "",
              "| 组 | 提交数：全部 → 精简 | 多写的代码行：全部 → 精简 | 核对题成绩：原来 / 全部 / 精简 | 精简减全部（95% 区间） | 每千题费用（元）：原来 / 全部 / 精简 |",
              "|---|---|---|---|---|---|"]
    for _, g, _ in done:
        lean, count, before, after = g["lean"], len(g["steps"]), 100 * g["real"][0], 100 * g["real"][-1]
        if not lean:
            lines.append(f"| {g['name']} | {count}，都要留下 | {g['lines']:+d} | {before:.1f} / {after:.1f} | | "
                         + (" / ".join(f"{c:.2f}" for c in g["cost"]) if g["cost"] else "不问模型") + " |")
            continue
        split = f"（{len(lean['by_model'])} 个由模型拆）" if lean["by_model"] else ""
        lines.append(f"| {g['name']} | {count} → {count - len(lean['gone'])}{split} | {g['lines']:+d} → {lean['lines']:+d} | "
                     f"{before:.1f} / {after:.1f} / {100 * lean['real']:.1f} | {points(lean['versus'])} | "
                     + (" / ".join(f"{c:.2f}" for c in (*g["cost"], lean["cost"])) if g["cost"] else "不问模型") + " |")
    lines += ["", "## 每个提交", "", "| 组 | 改了什么（DeepSeek 写的） | 开发题 | 复验 | 核对题 |", "|---|---|---|---|---|"]
    lines += [f"| {name} | {s['title']}{'（' + '、'.join(s['files']) + '）' if s['files'] else ''} | {100 * s['dev']:+.1f} | {s['verdict']}{'：' + points(s['seen']) if s['seen'] else ''} | {points(s['real'])} |"
              for _, name, s in steps]
    asked, spent = sum(r["paid"]["calls"] for r in records), sum(r["paid"]["yuan"] for r in records)
    proposed = {k: sum(r["proposing"][k] for r in records) for k in ("calls", "input", "output")}
    lines += ["", f"花费按半价时段的单价算：{f'答题 {asked} 次提问，{spent:.2f} 元；' if asked else ''}"
              f"提想法和拆改动 {proposed['calls']} 次，约 {price(PRICES, proposed | {'cached': 0}):.2f} 元。", ""]
    notes = TASK_FILES / notes
    text = "\n".join(lines) + ("\n" + notes.read_text(encoding="utf-8") if notes.exists() else "")
    (HERE / file).write_text(text, encoding="utf-8")
    print(text)
    return done


if __name__ == "__main__":
    {"run": lambda task, rep: run(task, int(rep)), "table": table}[sys.argv[1]](*sys.argv[2:])
