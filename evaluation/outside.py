"""复验别人公开的提交：Claude Code、Codex、Cursor、Antigravity 在同一个任务上各自留下的 Git 历史。

来源是 Askarbekuly 等人的 Autoresearch with Coding Agents（arXiv 2607.18064）第二项研究。每个智能体反复改 solution.py，
在 151 行开发题上涨了就提交；另有 107 行留出题，它们没见过。任务是把语音识别出来的朗诵文字对上原文，并按句切开。

做法在看留出题的结果之前就定好：
- 12 串提交全部复验，不挑。每一版代码在隔离环境里答同样的题，再用本项目的 audit 逐个判断。
- 每行的得分在 0 到 1 之间：朗诵的行，取“句子编号全对”和“切分正确率”的平均；不是朗诵的行，正确拒答得 1 分。
  编号和切分怎么算对，直接调用论文自己的 eval.py。
- 107 行题分 3 批，看完为止。没有剩下的新题，所以不做精简版。

别人的代码没有写许可证，所以不放进本仓库，要自己下载：
  git clone https://github.com/nurlingo/autoresearch data/eval/third/autoresearch   （用的是 7803f5f）
  https://huggingface.co/datasets/nurlingo/quran-recitation-detect-split 里的三个文件，放到 data/eval/third/set（CC BY 4.0）

运行（不问模型，不花钱，约二十分钟）：uv run --locked python evaluation/outside.py
"""

import json
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
from statistics import mean, stdev
from tempfile import TemporaryDirectory

from research_loop.campaign import Stage
from research_loop.explore import (BETTER, BROKEN, UNSURE, WORSE, code_id, explore, load_plan, overview, read_commits,
                                   run_once)
from research_loop.journal import Journal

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
    """一串提交：逐个复验，再算出每一版在开发题和全部留出题上的得分。"""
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
    start = subprocess.run(["git", "-C", folder, "rev-list", "--max-parents=0", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
    if start == subprocess.run(["git", "-C", folder, "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip():
        return {"name": name, "steps": [], "note": "公开的历史里只有起点，没有留下提交"}
    original, commits = read_commits(plan, f"{start}..HEAD")
    journal = Journal(Path(place) / f"{name}.sqlite3")
    study = explore(journal, plan, original, commits=commits)
    view = overview(journal, study)
    ran = {(c["code"], c["split"], c["seed"]): c["row"] for r in journal.list_artifacts(study) if r["stage"] == Stage.EXECUTION
           for c in [r["content"]]}
    chain = [original, *(c["files"] for c in commits)]
    with ThreadPoolExecutor(6) as pool:
        jobs = {(code_id(files), split, seed): pool.submit(run_once, plan, files, split, seed) for files in chain
                for split, seed in (("dev", 0), *(("test", s) for s in range(BATCHES))) if (code_id(files), split, seed) not in ran}
        ran |= {key: job.result() for key, job in jobs.items()}

    def points(split, seeds):  # 有一批跑不起来，这一版就没有成绩
        rows = [[ran[code_id(files), split, seed].get("items") for seed in seeds] for files in chain]
        return [{k: v for items in line for k, v in items.items()} if all(line) else None for line in rows]
    dev, real = points("dev", [0]), points("test", range(BATCHES))
    steps = []
    for i, (commit, idea) in enumerate(zip(commits, view["ideas"], strict=True)):
        proof = idea["proof"]
        look = proof["looks"][-1] if proof["looks"] else None
        steps.append({"id": commit["id"], "title": commit["title"], "verdict": proof["verdict"], "error": proof["error"], "look": look,
                      "dev": _gap(dev[i + 1], dev[i]), "real": _gap(real[i + 1], real[i])})
    return {"name": name, "steps": steps, "dev": [_mean(x) for x in dev], "real": [_mean(x) for x in real],
            "whole": view["conclusion"]["text"]}


def _mean(points):
    return mean(points.values()) if points else None


def _gap(new, old):
    """平均差距和普通的 95% 区间。有一版跑不起来时没有结果。"""
    if not new or not old:
        return None
    diffs = [new[k] - old[k] for k in old]
    margin = 1.96 * stdev(diffs) / len(diffs) ** .5
    return [mean(diffs), mean(diffs) - margin, mean(diffs) + margin]


def table():
    runs = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(OUT.glob("*.json"))]
    pct = lambda v: "跑不起来" if v is None else f"{100 * v:.1f}"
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
    lines += ["", "按标签合计：", "", "| 标签 | 提交数 | 开发题上合计涨了 | 留出题上合计涨了 |", "|---|---|---|---|"]
    for verdict in (BETTER, WORSE, UNSURE):
        some = [s for s in steps if s["verdict"] == verdict and s["dev"] and s["real"]]
        if some:
            lines.append(f"| {verdict} | {len(some)} | {100 * sum(s['dev'][0] for s in some):+.1f} | {100 * sum(s['real'][0] for s in some):+.1f} |")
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
                (OUT / f"{bundle.stem}.json").write_text(json.dumps(result, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
                print(bundle.stem, len(result["steps"]), "个提交", flush=True)
    table()
