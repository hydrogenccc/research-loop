"""复验别人公开的提交：Claude Code、Codex、Cursor、Antigravity 在同一个任务上各自留下的 Git 历史。

来源是 Askarbekuly 等人的 Autoresearch with Coding Agents（arXiv 2607.18064）第二项研究。每个智能体反复改 solution.py，
在 151 行开发题上涨了就提交；另有 107 行留出题，它们没见过。任务是把语音识别出来的朗诵文字对上原文，并按句切开。

做法在看留出题的结果之前就定好：
- 12 串提交全部复验，不挑。每一版代码在隔离环境里答同样的题，再用和 audit 一样的判断代码逐个贴标签。
- 每行的得分在 0 到 1 之间：朗诵的行，取“句子编号全对”和“切分正确率”的平均；不是朗诵的行，正确拒答得 1 分。
  编号和切分怎么算对，直接调用论文自己的 eval.py。
- 107 行题分 3 批，看完为止。没有剩下的新题，所以不做精简版。

别人的代码没有写许可证，所以不放进本仓库，要自己下载：
  git clone https://github.com/nurlingo/autoresearch data/eval/third/autoresearch   （用的是 7803f5f）
  https://huggingface.co/datasets/nurlingo/quran-recitation-detect-split 里的三个文件，放到 data/eval/third/set（CC BY 4.0）

运行（不问模型，不花钱，约二十分钟）：uv run --locked python evaluation/outside.py
只重算标签和表格（用存下来的逐题得分，几秒钟）：uv run --locked python evaluation/outside.py table
"""

import json
import random
import re
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from itertools import accumulate
from pathlib import Path
from statistics import mean, stdev
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from research_loop.commits import apply, read_commits
from research_loop.lab import BETTER, BROKEN, UNSURE, WORSE
from research_loop.plan import load_plan
from research_loop.prove import watch
from research_loop.runner import run_once

HERE = Path(__file__).resolve().parent
THIRD, OUT = HERE.parent / "data" / "eval" / "third", HERE / "outside_runs"
SOURCE, BATCHES = THIRD / "autoresearch", 3
DIGESTS = {"autoresearch/eval.py": "2b67e2cc", "set/train.csv": "fa2cb114", "set/test.csv": "deef397e", "set/quran_ref.json": "0795fe4e"}
NAMES = {"claude": "Claude Code", "codex": "Codex", "cursor": "Cursor", "antigravity": "Antigravity"}


def check_sources():
    for name, digest in DIGESTS.items():
        if not sha256((THIRD / name).read_bytes()).hexdigest().startswith(digest):
            raise SystemExit(f"{name} 和登记时用的不是同一个版本")


def one_run(name, place):
    """一串提交：每一版代码在隔离环境里答全部开发题和留出题，存下逐题得分。"""
    folder = Path(place) / name
    subprocess.run(["git", "clone", "-q", SOURCE / "runs" / f"{name}.bundle", folder], check=True)
    for file in ("task.py", "rows.py"):
        shutil.copyfile(HERE / "outside_task" / file, folder / file)
    (folder / "data").mkdir(exist_ok=True)
    shutil.copyfile(THIRD / "set" / "quran_ref.json", folder / "data" / "quran_ref.json")
    (folder / "plan.json").write_text(json.dumps({
        "goal": f"{name}：把识别出来的朗诵文字对上原文并切开", "metric": "score", "editable": ["solution.py"],
        "readable": ["rows.py", "data/quran_ref.json"], "by_item": True, "test_seeds": BATCHES, "lean_seeds": 0, "timeout": 900, "workers": 6,
        "prepare": ["{python}", "task.py", "prepare", "{split}", "{seed}", "{input}", "{answer}", str(THIRD / "set"), str(BATCHES)],
        "run": ["{python}", "rows.py", "{input}", "{output}", "{seed}"],
        "score": ["{python}", "task.py", "score", "{answer}", "{output}", str(SOURCE)]}, ensure_ascii=False), encoding="utf-8")
    plan, _ = load_plan(folder / "plan.json")

    def rev(*args):
        return subprocess.run(["git", "-C", folder, *args], check=True, capture_output=True, text=True).stdout.strip()
    start = rev("rev-list", "--max-parents=0", "HEAD")
    if start == rev("rev-parse", "HEAD"):
        return {"name": name, "steps": [], "note": "公开的历史里只有起点，没有留下提交"}
    original, commits = read_commits(plan, f"{start}..HEAD")
    chain = list(accumulate((c["files"] for c in commits), apply, initial=original))
    with ThreadPoolExecutor(6) as pool:
        jobs = [{split: [pool.submit(run_once, plan, files, split, seed) for seed in seeds]
                 for split, seeds in (("dev", [0]), ("real", range(BATCHES)))} for files in chain]
        found = [{split: [job.result().get("items") for job in batch] for split, batch in job.items()} for job in jobs]

    def scores(split):  # 按行号排好。有一批跑不起来，这一版就没有成绩
        rows = [{k: v for items in one[split] for k, v in items.items()} if all(one[split]) else None for one in found]
        return [row and [round(row[k], 4) for k in sorted(row)] for row in rows]
    return {"name": name, "steps": [{"id": c["id"], "title": c["title"]} for c in commits], "dev": scores("dev"), "real": scores("real")}


def judge(run):
    """用存下来的逐题得分给每个提交贴标签，和 audit 用的是同一段判断代码。"""
    real, last = run["real"], len(run["steps"])
    order = list(range(max(len(x) for x in real if x)))
    random.Random(20261228).shuffle(order)  # 和 outside_task/task.py 里分批的办法一样

    def values(versions, split, batches):
        return None, [[{"items": {i: real[v][i] for i in order[batches[0]::BATCHES]}} if real[v] else {"error": "跑不起来"}] for v in versions]
    pairs = {"all": (0, last)} | ({str(i): (i - 1, i) for i in range(1, last + 1)} if last > 1 else {})
    found = watch(SimpleNamespace(plan={"lower_is_better": False}, values=values), range(last + 1), pairs, range(BATCHES))
    return [found[str(i) if last > 1 else "all"] for i in range(1, last + 1)]


def _gap(scores, i):
    """第 i 版比前一版：平均差距和普通的 95% 区间。有一版跑不起来时没有结果。"""
    new, old = scores[i], scores[i - 1]
    if not new or not old:
        return None
    diffs = [a - b for a, b in zip(new, old, strict=True)]
    margin = 1.96 * stdev(diffs) / len(diffs) ** .5
    return [mean(diffs), mean(diffs) - margin, mean(diffs) + margin]


def table():
    runs = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(OUT.glob("*.json"))]
    for r in runs:
        for i, proof in enumerate(judge(r) if r["steps"] else [], 1):
            r["steps"][i - 1] |= {"verdict": proof["verdict"], "look": proof["looks"][-1] if proof["looks"] else None,
                                  "dev": _gap(r["dev"], i), "real": _gap(r["real"], i)}
    pct = lambda scores: "跑不起来" if scores is None else f"{100 * mean(scores):.1f}"
    gap = lambda g: "—" if g is None else f"{100 * g[0]:+.1f}（{100 * g[1]:+.1f} 至 {100 * g[2]:+.1f}）"
    steps = [s | {"run": r["name"]} for r in runs for s in r["steps"]]
    lines = ["# 复验别人公开的提交", "", "由 `evaluation/outside.py` 生成。" + __doc__.split("\n\n")[0].split("：", 1)[1].rstrip("。") + "。", "",
             "提交来自 [Autoresearch with Coding Agents](https://arxiv.org/abs/2607.18064) 公开的历史，数据来自"
             "[作者发布的数据集](https://huggingface.co/datasets/nurlingo/quran-recitation-detect-split)（CC BY 4.0）。"
             "做法写在程序开头，在看留出题的结果之前就提交了。得分和差距的单位都是百分点。", "",
             "| 智能体和轮次 | 提交数 | 开发题得分：开始 → 最后 | 留出题得分：开始 → 最后 | 真有用 / 变差了 / 看不出 / 运行失败 |", "|---|---|---|---|---|"]
    for r in runs:
        agent, rep = r["name"].split("-")[:2]
        if not r["steps"]:
            lines.append(f"| {NAMES[agent]} {rep[1:]} | 0 | {r['note']} | | |")
            continue
        count = " / ".join(str(sum(s["verdict"] == v for s in r["steps"])) for v in (BETTER, WORSE, UNSURE, BROKEN))
        lines.append(f"| {NAMES[agent]} {rep[1:]} | {len(r['steps'])} | {pct(r['dev'][0])} → {pct(r['dev'][-1])} | {pct(r['real'][0])} → {pct(r['real'][-1])} | {count} |")
    lines += ["", "按标签看，平均每个提交：", "", "| 标签 | 提交数 | 开发题上平均涨了 | 留出题上平均涨了 |", "|---|---|---|---|"]
    for verdict in (BETTER, WORSE, UNSURE):
        some = [s for s in steps if s["verdict"] == verdict and s["dev"] and s["real"]]
        if some:
            lines.append(f"| {verdict} | {len(some)} | {100 * mean(s['dev'][0] for s in some):+.1f} | {100 * mean(s['real'][0] for s in some):+.1f} |")
    lines += ["", "## 每个提交", "", "| 智能体和轮次 | 提交说明（原文） | 开发题 | 复验 | 留出题（普通的 95% 区间） |", "|---|---|---|---|---|"]
    for s in steps:
        agent, rep = s["run"].split("-")[:2]
        look = s["look"]
        proof = s["verdict"] + (f"：{100 * look['diff']:+.1f}（{100 * look['low']:+.1f} 至 {100 * look['high']:+.1f}）" if look else "")
        lines.append(f"| {NAMES[agent]} {rep[1:]} | {s['title'].replace('|', '/')[:110]} | {'—' if not s['dev'] else format(100 * s['dev'][0], '+.1f')} | {proof} | {gap(s['real'])} |")
    notes = HERE / "outside_task" / "CONCLUSIONS.md"
    text = "\n".join(lines) + "\n" + ("\n" + notes.read_text(encoding="utf-8") if notes.exists() else "")
    (HERE / "OUTSIDE.md").write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    if sys.argv[1:] != ["table"]:
        check_sources()
        OUT.mkdir(exist_ok=True)
        with TemporaryDirectory() as place:
            for bundle in sorted((SOURCE / "runs").glob("*.bundle")):
                result = one_run(bundle.stem, Path(place).resolve())
                text = json.dumps(result, ensure_ascii=False, indent=1)
                text = re.sub(r"\[\n[\d.,\s-]+\]", lambda m: re.sub(r"\s+", "", m[0]), text)  # 一串数字写在一行里
                (OUT / f"{bundle.stem}.json").write_text(text + "\n", encoding="utf-8")
                print(bundle.stem, len(result["steps"]), "个提交", flush=True)
    table()
