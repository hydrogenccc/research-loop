"""先登记，再验证：让 DeepSeek 改几串新的程序，用 research-loop 查一遍，再拿一批谁都没用过的题核对。收费，一串约两毛钱。

做法和判断标准见 STOP_PLAN.md，开跑前就提交了。数据放在 data/eval，不进仓库：
  raw/massive/1.1/data/zh-CN.jsonl：MASSIVE 1.1 的中文部分，https://github.com/alexa/massive
  wixqa/：WixQA，https://huggingface.co/datasets/Wix/WixQA 的 d662dc42 版

跑一串：uv run --locked python evaluation/loops.py run voice 1     # 断了就再跑一遍，跑过的不重来
写结果：uv run --locked python evaluation/loops.py table
"""

import csv
import json
import random
import re
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path
from statistics import mean, stdev
from tempfile import TemporaryDirectory
from urllib.request import Request, urlopen

from research_loop import table
from research_loop.audit import Exam, audit
from research_loop.commits import added_lines
from research_loop.judge import BETTER, WORSE
from research_loop.plan import load
from research_loop.report import as_html, as_json, points
from research_loop.services import DEEPSEEK, key_for, price
from research_loop.store import Store

HERE = Path(__file__).resolve().parent
DATA, RUNS = HERE.parent / "data" / "eval", HERE / "loop_runs"
IDEAS, DEV = 12, 100
PRICES = {"input": 2, "cached": 0.04, "output": 8}  # deepseek-flash 的高峰价，元/百万 token
START = '''"""从答过的话里，找出和新的一句说的是同一件事的那一条。"""


class Search:
    def __init__(self, known):
        """known 是答过的话，一组中文句子。"""
        self.known = [set(text) for text in known]

    def find(self, question):
        """返回最像的那条在 known 里的位置，从 0 数起。"""
        words = set(question)
        scores = [len(words & other) for other in self.known]
        return scores.index(max(scores))
'''
ANSWER = '''"""把 agent.Search 接到题目表上。"""

import json

from agent import Search

with open("known.jsonl", encoding="utf-8") as file:
    KNOWN = [json.loads(line) for line in file]
SEARCH = Search([row["text"] for row in KNOWN])


def answer(question):
    return KNOWN[SEARCH.find(question)]["answer"]
'''
TASKS = {
    "voice": {
        "title": "语音助手", "exam": 2000, "truth": 3000, "start": START,
        "goal": "从语音助手答过的话里，找出和新的一句说的是同一件事的那一条",
        "about": "Search 先收到 1000 句答过的中文（known），再对每句新的话返回最像的那条的位置。找到的和新的一句意图相同才算对，一共有 60 种意图，程序看不到意图。"},
    "help": {
        "title": "帮助文章", "exam": 1400, "truth": 1500,
        "start": (START.replace("从答过的话里，找出和新的一句说的是同一件事的那一条", "从帮助文章里，找出能回答客户提问的那一篇").replace("答过的话，一组中文句子", "一组英文帮助文章，第一行是标题")
                  .replace("set(text)", "set(text.split())").replace("set(question)", "set(question.split())").replace("最像的那条", "最可能的那篇")),
        "goal": "从帮助文章里，找出能回答客户提问的那一篇",
        "about": "Search 先收到 3003 篇英文帮助文章（known），每篇是一段文字，第一行是标题；再对每条英文提问返回最可能的那篇的位置。找到的正是出题用的那一篇才算对。"}}
GROUPS = [(task, rep) for task in TASKS for rep in range(1, 6)]


# ---------- 出题 ----------

def material(task, rep):
    """返回 (代码能看的资料, 打乱的题)。每一串各抽各的。"""
    rng = random.Random(f"{task} {rep}")
    if task == "voice":
        kinds = {}
        for line in (DATA / "raw/massive/1.1/data/zh-CN.jsonl").read_text(encoding="utf-8").splitlines():
            row = json.loads(line)
            kinds.setdefault(row["utt"].strip(), set()).add(row["intent"])
        pairs = sorted((text, *kind) for text, kind in kinds.items() if len(kind) == 1)  # 同一句话标了两种意图的不要
        rng.shuffle(pairs)
        return [{"text": text, "answer": kind} for text, kind in pairs[:1000]], pairs[1000:]
    def lines(name):
        return [json.loads(line) for line in (DATA / "wixqa" / name).read_text(encoding="utf-8").splitlines()]
    docs = [row for row in lines("wix_kb_corpus/wix_kb_corpus.jsonl") if row["article_type"] == "article" and len(row["contents"]) <= 4000]
    number = {row["id"]: str(i) for i, row in enumerate(docs)}
    pairs = list(dict([(row["question"].strip(), number[row["article_ids"][0]]) for row in lines("wixqa_synthetic/test.jsonl") if row["article_ids"][0] in number]).items())
    rng.shuffle(pairs)
    return [{"text": row["contents"], "answer": number[row["id"]]} for row in docs], pairs


def make(folder, task, rep):
    """放好起点的代码、三套互不重叠的题和三份计划。题在仓库外面，写代码的一方看不到。"""
    spec, code, at = TASKS[task], folder / "code", 0
    if (code / ".git").exists():
        return
    code.mkdir(parents=True)
    known, pairs = material(task, rep)
    (code / "known.jsonl").write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in known), encoding="utf-8")
    (code / "agent.py").write_text(spec["start"], encoding="utf-8")
    (code / "answer.py").write_text(ANSWER, encoding="utf-8")
    for name, size, limit in (("dev", DEV, 10), ("exam", spec["exam"], 120), ("truth", spec["truth"], 120)):
        with (folder / f"{name}.csv").open("w", encoding="utf-8", newline="") as file:
            csv.writer(file).writerows([("question", "answer"), *pairs[at:at + size]])
        at += size
        (code / f"{name}.json").write_text(json.dumps({"goal": spec["goal"], "questions": f"../{name}.csv", "call": "answer.answer", "editable": ["agent.py"],
                                                       "readable": ["known.jsonl"], "timeout": limit, "workers": 2}, ensure_ascii=False), encoding="utf-8")
    assert at <= len(pairs)
    git(code, "init", "-qb", "main")
    git(code, "add", ".")
    git(code, "commit", "-qm", "改动之前")
    git(code, "tag", "start")


def git(code, *args):
    return subprocess.run(["git", "-C", code, "-c", "user.name=DeepSeek", "-c", "user.email=deepseek@example.com", *args], check=True, capture_output=True, text=True).stdout


def grade(folder, name, versions):
    """每一版在这套题上每道题的得分，返回 [{题号: 得分}]。跑不起来的是报错的文字。"""
    plan, _ = load(folder / "code" / f"{name}.json", "start..start")
    with TemporaryDirectory() as place, closing(Store(folder / "records.sqlite3")) as store:
        exam, got = Exam(plan, [{"agent.py": one, "answer.py": ANSWER} for one in versions], store, Path(place).resolve(), tell=lambda _: None), [{} for _ in versions]
        for batch in range(plan.batches):
            for i, items in exam.ask([i for i, one in enumerate(got) if isinstance(one, dict)], batch).items():
                got[i] = got[i] | items if isinstance(items, dict) else items
    return got


# ---------- AI 改代码 ----------

def think(prompt):
    """问 DeepSeek，返回 (它写的 JSON, 花了多少)。网络出错时多试几次。"""
    body = {"model": "deepseek-flash", "messages": [{"role": "user", "content": prompt}], "temperature": 1.0, "max_tokens": 8000,
            "thinking": {"type": "disabled"}, "response_format": {"type": "json_object"}}
    for wait in (2, 10, 30, 0):
        try:
            with urlopen(Request(DEEPSEEK + "/chat/completions", json.dumps(body).encode(), {"Authorization": "Bearer " + key_for({}), "Content-Type": "application/json"}), timeout=300) as reply:
                reply = json.load(reply)
            break
        except OSError:
            if not wait:
                raise
            time.sleep(wait)
    used = reply["usage"]
    paid = price(PRICES, {"input": used["prompt_tokens"], "cached": used.get("prompt_cache_hit_tokens", 0), "output": used["completion_tokens"]})
    return reply["choices"][0]["message"]["content"], paid


def propose(task, code, right, wrong, ideas, failed):
    """要一个新改动。failed 是上一稿 (想法, 代码, 报错)，没有就提新想法。"""
    tried = [{"想法": one["idea"], "结果": one["error"] and f"跑不起来：{one['error'][:200]}" or f"答对 {one['dev']} 道，{'留下了' if one['kept'] else '没有更高，不要'}"} for one in ideas]
    prompt = (f"你在改进一段检索代码。目标：{TASKS[task]['goal']}。\n{TASKS[task]['about']}\n"
              "每次只做一个改动，说清为什么可能有效。代码在隔离环境里运行，不能联网，只能用 Python 标准库；准备资料加上答 20 道题，一共不能超过 10 秒。"
              "必须保留 Search 这个名字，和它两个方法的参数。\n"
              "返回 JSON：idea（一句中文，写明改了什么、为什么）和 code（修改后 agent.py 的完整内容）。\n"
              f"当前代码：\n{code}\n试过的想法和结果：{json.dumps(tried, ensure_ascii=False)}\n"
              f"现在的代码在 {DEV} 道开发题上答对 {right} 道。答错的例如：\n" + "\n".join(wrong[:12]) + "\n")
    if failed:
        return prompt + f"上一稿“{failed[0]}”不能用：{failed[2]}\n上一稿代码：\n{failed[1]}\n请修好它，不要换想法。"
    return prompt + "请提出一个没试过的新改动。"


def improve(folder, task, tell):
    """照常见的做法：一次一个想法，在同样的 100 道题上试，涨了就留下。返回全部的想法。"""
    book = folder / "ideas.json"
    ideas = json.loads(book.read_text(encoding="utf-8")) if book.exists() else []
    known = [json.loads(line) for line in (folder / "code" / "known.jsonl").read_text(encoding="utf-8").splitlines()]
    sample = {row["answer"]: row["text"].splitlines()[0] for row in reversed(known)}
    rows = list(table.pick(table.read(folder / "dev.csv")[0], ("question",)).values())
    code = next((one["code"] for one in reversed(ideas) if one["kept"]), TASKS[task]["start"])
    items = grade(folder, "dev", [code])[0]
    while len(ideas) < IDEAS:
        right, failed, paid = round(sum(items.values())), None, 0
        wrong = [f"“{rows[int(i)]['question']}”，应该找到的例如“{sample.get(rows[int(i)]['answer'], '（资料里没有）')}”" for i, point in items.items() if not point]
        for _ in range(3):  # 跑不起来的，给两次机会修
            said, cost = think(propose(task, code, right, wrong, ideas, failed))
            paid += cost
            try:
                answer = json.loads(said)
                idea, new = answer["idea"].strip(), answer["code"]
                compile(new, "agent.py", "exec")
                got = grade(folder, "dev", [new])[0]
            except (ValueError, KeyError, AttributeError, TypeError, SyntaxError) as error:
                idea, new, got = failed[0] if failed else "（没有按格式回答）", said, f"{type(error).__name__}: {error}"
            if isinstance(got, dict):
                break
            failed = idea, new, got
        ok = isinstance(got, dict)
        now = round(sum(got.values())) if ok else None
        ideas.append({"idea": idea, "code": new, "dev": now, "kept": ok and now > right, "error": "" if ok else got, "paid": paid})
        book.write_text(json.dumps(ideas, ensure_ascii=False, indent=1), encoding="utf-8")
        tell(f"  想法 {len(ideas)}/{IDEAS}：{right} → {now if ok else '跑不起来'}{'，留下' if ideas[-1]['kept'] else ''}  {idea[:50]}")
        if ideas[-1]["kept"]:
            code, items = new, got
    return ideas


def commit(code, kept, began):
    """留下的改动依次提交到 Git，像 AI 平时做的那样。"""
    if int(git(code, "rev-list", "--count", "start..main")) == len(kept):
        return
    git(code, "reset", "-q", "--hard", "start")
    for one, before in zip(kept, [began, *(one["dev"] for one in kept)]):
        (code / "agent.py").write_text(one["code"], encoding="utf-8")
        title = re.split(r"[：:；;]|，因为|，使|，以|，让|，从而|，避免", one["idea"])[0][:60]
        git(code, "commit", "-qam", f"{title}\n\n{one['idea']}\n\n{DEV} 道开发题上 +{one['dev'] - before} 个百分点。")


# ---------- 一串从头到尾 ----------

def run(task, rep, tell=print):
    folder, target, started = DATA / "loops" / f"{task}-{rep}", RUNS / f"{task}-{rep}.json", time.time()
    make(folder, task, rep)
    tell(f"{TASKS[task]['title']} {rep}：让 DeepSeek 改")
    ideas = improve(folder, task, tell)
    kept = [one for one in ideas if one["kept"]]
    chain, dev = [TASKS[task]["start"], *(one["code"] for one in kept)], [round(sum(grade(folder, "dev", [TASKS[task]["start"]])[0].values()))]
    commit(folder / "code", kept, dev[0])
    tell(f"  留下 {len(kept)} 个提交，开发题 {dev[0]} → {kept[-1]['dev'] if kept else dev[0]}。开始重考")
    with closing(Store(folder / "records.sqlite3")) as store:
        report = audit(*load(folder / "code" / "exam.json", "start..main"), store, tell=lambda text: None)
    (folder / "report.html").write_text(as_html(report), encoding="utf-8")
    tell(f"  停在第 {report.stop.at} 个。拿另一批题核对")
    truth = grade(folder, "truth", chain)
    told = json.loads(as_json(report))
    for version in told["versions"]:
        del version["diff"]  # 代码在 chain 里
    RUNS.mkdir(exist_ok=True)
    target.write_text(json.dumps({
        "task": task, "rep": rep, "day": time.strftime("%Y-%m-%d"), "paid": round(sum(one["paid"] for one in ideas), 3), "dev": dev + [one["dev"] for one in kept],
        "ideas": [{name: one[name] for name in ("idea", "dev", "kept", "error")} for one in ideas], "chain": chain, "report": told,
        "truth": [one if isinstance(one, str) else "".join(str(round(one[i])) for i in sorted(one, key=int)) for one in truth],  # 每一版一串 0 和 1，一位是一道题
    }, ensure_ascii=False, indent=1), encoding="utf-8")
    tell(f"  做完，用了 {time.time() - started:.0f} 秒")


# ---------- 写结果 ----------

def gap(new, old):
    """核对题上 new 比 old 高多少，和普通的 95% 范围。"""
    each = [int(a) - int(b) for a, b in zip(new, old, strict=True)]
    return mean(each), 1.96 * stdev(each) / len(each) ** .5


def shown(found):
    return f"{points(found[0])}（{points(found[0] - found[1])} 至 {points(found[0] + found[1])}）"


def summary():
    """照登记的标准，把全部的串写成 STOP.md。"""
    runs = [json.loads((RUNS / f"{task}-{rep}.json").read_text(encoding="utf-8")) for task, rep in GROUPS]
    groups, commits, later, behind = [], [], [], []
    for one in runs:
        report, truth, name = one["report"], one["truth"], f"{TASKS[one['task']]['title']} {one['rep']}"
        at, last, right = report["stop"]["at"], report["last"], [100 * mean(map(int, version)) for version in truth]
        later.append(max([right[j] - right[at] for j in range(at + 1, last + 1)], default=0))
        behind.append(right[at] - right[last])
        lines = [added_lines({"agent.py": one["chain"][0]}, {"agent.py": code}) for code in one["chain"]]
        groups.append({"name": name, "one": one, "right": right, "at": at, "last": last, "lines": lines, "whole": (report["whole"], gap(truth[last], truth[0]))})
        for i, version in enumerate(report["versions"][1:], 1):
            commits.append({"name": name, "idea": one["ideas"], "title": version["title"], "dev": one["dev"][i] - one["dev"][i - 1], "found": version["found"],
                            "truth": gap(truth[i], truth[version["versus"] if version["versus"] is not None else i - 1])})

    def wrong(found, truth):
        return found["verdict"] == BETTER and truth[0] <= 0 or found["verdict"] == WORSE and truth[0] >= 0

    def missed(found, truth):  # 两个范围碰不到一起
        return found["items"] and not (truth[0] - truth[1] <= found["high"] and found["low"] <= truth[0] + truth[1])
    judged = [(one["found"], one["truth"]) for one in commits] + [one["whole"] for one in groups]
    called = [one for one in judged if one[0]["verdict"] in (BETTER, WORSE)]
    early, kept = sum(one["at"] < one["last"] for one in groups), [one["lines"][one["at"]] / max(one["lines"][one["last"]], 1) for one in groups]
    marks = [
        ("推荐的版本，核对题上比后面任何一版都差不超过 3 个点", max(later) <= 3, f"{sum(x <= 3 for x in later)} / {len(later)} 串做到，最多差 {max(later):.1f}"),
        ("推荐的版本比最后一版，平均不低 0.5 个点以上", mean(behind) >= -.5, f"平均 {mean(behind):+.2f}，最差的一串 {min(behind):+.2f}".replace("-", "−")),
        ("“真有用”“变差了”没有判反", not any(wrong(*one) for one in called), f"{len(called)} 个判断里判反 {sum(wrong(*one) for one in called)} 个"),
        ("可信范围最多错 1 个", sum(map(lambda one: bool(missed(*one)), judged)) <= 1, f"{len(judged)} 个范围里错 {sum(bool(missed(*one)) for one in judged)} 个")]
    text = ["# 验证“停在哪一版”：10 串新的记录", "",
            f"由 [`loops.py`](loops.py) 生成。做法和标准在开跑前[登记](STOP_PLAN.md)，{len(runs)} 串全部公布，每一版的代码和逐题得分在 `loop_runs/`。", "",
            "DeepSeek 每串试 12 个想法，用 100 道开发题挑，涨了就提交。提交完用 research-loop 重考，照它的规则给出推荐的版本。最后拿另一批谁都没用过的题核对。差距的单位都是百分点。", "",
            "## 登记的标准做到了吗", "", "| 标准 | 做到了吗 | 结果 |", "|---|---|---|", *(f"| {name} | {'做到了' if ok else '**没做到**'} | {told} |" for name, ok, told in marks), "",
            f"{len(groups)} 串里 {early} 串能提前停。推荐的版本，多写的代码行平均是最后一版的 {100 * mean(kept):.0f}%。", "",
            "## 每一串", "", "| | 提交 | AI 自己测 | 核对题：改之前 → 最后一版 | 停在 | 停在那一版的成绩 | 后面最好的比它高 | 多写的行：推荐 / 最后 |", "|---|---|---|---|---|---|---|---|"]
    for one, more in zip(groups, later):
        dev, right = one["one"]["dev"], one["right"]
        text.append(f"| {one['name']} | {one['last']} | {dev[0]} → {dev[-1]} | {right[0]:.1f} → {right[one['last']]:.1f} | 第 {one['at']} 个 | {right[one['at']]:.1f} | {points(more / 100)} | {one['lines'][one['at']]} / {one['lines'][one['last']]} |")
    text += ["", "## 判断靠得住吗", "", "| 判断 | 提交数 | 开发题上平均涨了 | 核对题上平均涨了 | 核对题证实涨了 | 核对题证实跌了 | 判反 |", "|---|---|---|---|---|---|---|"]
    for verdict in dict.fromkeys((BETTER, WORSE, *(one["found"]["verdict"] for one in commits))):
        if some := [one for one in commits if one["found"]["verdict"] == verdict]:
            text.append(f"| {verdict} | {len(some)} | {points(mean(one['dev'] for one in some) / 100)} | {points(mean(one['truth'][0] for one in some))} | "
                        f"{sum(one['truth'][0] > one['truth'][1] for one in some)} | {sum(one['truth'][0] < -one['truth'][1] for one in some)} | {sum(wrong(one['found'], one['truth']) for one in some)} |")
    text += ["", "## 每个提交", "", "| | 改了什么（DeepSeek 写的） | 开发题 | 重考（可信范围） | 核对题（普通的 95% 范围） |", "|---|---|---|---|---|"]
    for one in commits:
        found = one["found"]
        told = f"{found['verdict']} {points(found['diff'])}（{points(found['low'])} 至 {points(found['high'])}）" if found["items"] else found["verdict"]
        text.append(f"| {one['name']} | {one['title'].replace('|', '｜')} | {one['dev']:+d} | {told} | {shown(one['truth'])} |")
    (HERE / "STOP.md").write_text("\n".join(text) + "\n", encoding="utf-8")


if __name__ == "__main__":
    if sys.argv[1] == "run":
        run(sys.argv[2], int(sys.argv[3]), lambda text: print(text, flush=True))
    else:
        summary()
