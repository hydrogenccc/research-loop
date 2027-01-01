"""把一串提交从头到尾检查一遍：每一版答同样的没见过的题，回答三个问题，写成一份报告。"""

from __future__ import annotations

import math
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, replace
from pathlib import Path
from tempfile import TemporaryDirectory

from research_loop import AuditError, sandbox, table
from research_loop.commits import (
    added_lines,
    apply,
    check_exam,
    describe,
    diff_text,
    read_commits,
)
from research_loop.judge import (
    BETTER,
    BROKEN,
    EACH,
    STOP,
    WHOLE,
    Found,
    rate,
    stop,
    watch,
)
from research_loop.plan import code_id, digest_of
from research_loop.report import Report, Version
from research_loop.runner import prepare, run_once
from research_loop.services import key_for, price, services
from research_loop.store import Purse, money
from research_loop.trouble import explain

FIRST = "改动之前的那一版"


class Exam:
    """考场：哪一版代码，答第几批题，每道题得几分。答过的存着，不答第二遍。"""

    def __init__(self, plan, files, store, place, isolated=True, tell=print, budget=None):
        self.plan, self.files, self.store, self.place, self.isolated, self.tell = plan, files, store, place, isolated, tell
        self.ids, self.rows, self.papers, self.new = [code_id(one) for one in files], {}, {}, set()  # new 是这次新跑的
        self.marks = table.marks(plan) if plan.questions else [self.paper(0).asked]  # 自己写的出题程序，看不出一道一道的题
        self.name = digest_of(plan.rules, plan.batches, self.marks, self.ids)[:16]  # 同样的代码、题和考法，就是同一次检查，换台电脑再跑也不算新的
        self.purse = Purse(store, self.name, budget or plan.model.get("budget", math.inf))
        self.before = store.begin(self.name)  # 开跑之前就存着多少条结果

    def paper(self, batch):
        if batch not in self.papers:
            self.papers[batch] = prepare(self.plan, batch, self.place / str(batch))
        return self.papers[batch]

    def row(self, version, batch):
        """这一版答这一批的记录。以前答过的从存着的里面找，没答过是 None。"""
        at = self.ids[version], batch
        if at not in self.rows and (kept := self.store.run(self._key(at))):
            self.rows[at] = kept
        return self.rows.get(at)

    def _key(self, at):
        return digest_of(self.plan.setting, at[0], self.paper(at[1]).mark)

    def have(self, version, batch):
        """这一批是不是不用再答：这次检查里答过，或者开跑之前就存着，比如刚查过一遍，又加了一个提交再来。

        这次检查中断前答的，不算“存着”，这样接着跑才会和一口气跑完走同样的路。
        """
        at = self.ids[version], batch
        if at not in self.rows and self.before and (kept := self.store.run(self._key(at), self.before)):
            self.rows[at] = kept
        return at in self.rows

    def broken(self, version):
        """跑坏过，返回报错；没有就是空的。"""
        return next((explain(self.plan, row["error"]) for (code, _), row in self.rows.items() if code == self.ids[version] and row["status"] != "ok"), "")

    def ask(self, versions, batch):
        """让这几版都答第 batch 批题，返回 {版: {题号: 得分}}，跑坏的那一版是报错的文字。"""
        todo = {(self.ids[v], batch): self.files[v] for v in versions if self.row(v, batch) is None}
        if todo:
            self._run(todo, batch)
        rows = {v: self.row(v, batch) for v in versions}
        if batch and 0 in rows and rows[0]["status"] != "ok":  # 第一批就出问题的，check_first 会说
            raise AuditError(f"{FIRST}答到第 {batch + 1} 批题时出了问题，后面没法比较。{explain(self.plan, rows[0]['error'])}。处理好以后，再跑一次同样的命令，答过的不会重来")
        return {v: row["items"] if row["status"] == "ok" else explain(self.plan, row["error"]) for v, row in rows.items()}

    def _run(self, todo, batch):
        paper, started = self.paper(batch), time.monotonic()
        with ThreadPoolExecutor(min(self.plan.workers, len(todo))) as pool:
            jobs = {pool.submit(run_once, self.plan, files, paper, self.isolated, self.store, self.purse): at for at, files in todo.items()}
            try:
                for job in as_completed(jobs):
                    self._keep(jobs[job], job.result())
            except BaseException as error:
                pool.shutdown(wait=False, cancel_futures=True)  # 不再开新的
                while isinstance(error, KeyboardInterrupt) and not all(job.done() for job in jobs):
                    sandbox.stop_all()
                    time.sleep(0.1)
                for job, at in jobs.items():  # 已经在跑的等它跑完，也记下来：钱已经花了
                    if not job.cancelled() and not job.exception():
                        self._keep(at, job.result())
                raise
        took = time.monotonic() - started
        if (left := took * (self.plan.batches - batch - 1)) > 20:  # 很快就完的不用报
            more = "第一批要先给资料算向量，后面会快很多" if batch == 0 and "embedding" in self.plan.model else f"最多还要约 {math.ceil(left / 60)} 分钟"
            self.tell(f"第 {batch + 1}/{self.plan.batches} 批：{len(todo)} 版答完，用了 {took:.0f} 秒，{more}")

    def _keep(self, at, row):
        self.plan.check_unchanged()
        self.rows[at] = row
        self.new.add(at)
        if row["status"] == "ok":  # 跑坏的不存：也许是少装了东西、电脑太忙，下次再试
            self.store.keep_run(self._key(at), row)

    def check_first(self):
        """改动之前的那一版先答一批。它有问题，后面的比较就没有意义，所以早点说，免得白跑一晚上。"""
        self.ask([0], 0)
        row = self.row(0, 0)
        if row["status"] != "ok":
            raise AuditError(f"{FIRST}就跑不起来，没法比较。{explain(self.plan, row['error'])}")
        if row.get("over"):
            raise AuditError(f"{FIRST}就把每次运行能问的 {self.plan.model['calls']} 次模型用完了，后面的题没问到。请在计划的 model 里把 calls 写大一些")
        if row.get("blank"):
            yield (f"注意：{FIRST}有 {row['blank']} 次提问得到空的回答：模型先思考，还没开口就用完了回答的长度。请把最多答多长写大，"
                   '或者关掉思考，DeepSeek 是在计划的 model 里写 "options": {"thinking": {"type": "disabled"}}')
        if "sample" in row:
            yield f"注意：{FIRST}一道题也没答对。要是答案的写法对不上，后面的结论就没有意义。比如 {row['sample']}"
        elif "errors" in row:
            yield f"注意：{FIRST}有 {row['errors']['count']} 道题出错，算没答对。{explain(self.plan, row['errors']['first'])}"

    def foresee(self):
        """每一版都答完第一批以后，估一下全部答完最多还要花多少。算向量的不估：知识库只算一次。"""
        rows = [self.rows[at]["model"] for at in self.new if at[1] == 0 and "model" in self.rows[at]]
        more, left = sum(used["paid"] - used["vectors"] for used in rows) * (self.plan.batches - 1), max(self.purse.most - self.purse.spent, 0)
        if more > left:
            return (f"注意：题全部答完，最多还要花约 {money(more)}，离上限只剩 {money(left)}，可能做到一半就停。"
                    "停下以后，加 --budget 写一个更高的上限，再跑一次同样的命令，就会接着来")
        return f"照第一批估算，题全部答完最多还要花约 {money(more)}" if more else ""

    # ---------- 写报告用的数字 ----------

    def answered(self, version):
        """这一版答过的题，{第几批: 记录}。只看这次用到的那几批。"""
        return {batch: row for batch in sorted(self.papers) if (row := self.row(version, batch)) and row["status"] == "ok"}

    def questions(self):
        """一共用了多少道题。"""
        return sum({batch: len(row["items"]) for (_, batch), row in self.rows.items() if row["status"] == "ok"}.values())

    def ahead(self, version, base):
        """在两版都答过的题上，这一版比 base 高多少。"""
        mine, other = self.answered(version), self.answered(base)
        gaps = [mine[batch]["items"][item] - other[batch]["items"][item] for batch in mine.keys() & other.keys() for item in mine[batch]["items"]]
        return sum(gaps) / len(gaps) if gaps else 0.0

    def dearer(self, version, base):
        """每道题的费用是 base 的几倍，按两版都答过的题算。没写单价就按 token 数算；没用模型和工具是 None。"""
        mine, other = self.answered(version), self.answered(base)
        new, old = (sum(_worth(self.plan, rows[batch]) for batch in mine.keys() & other.keys()) for rows in (mine, other))
        return new / old if old else None

    def each(self, version):
        """每千道题花多少钱。没写单价是 0。"""
        rows = self.answered(version).values()
        cost = sum(price(self.plan.model.get("prices"), row["model"]) for row in rows if "model" in row)
        return 1000 * cost / sum(len(row["items"]) for row in rows) if cost else 0.0


def audit(plan, history, store, isolated=True, tell=print, budget=None, require=""):
    """检查一串提交，返回报告。require 是用户的要求：better（要证明变好），no-worse（要证明最多差 margin）。"""
    if isolated and (why := sandbox.why_not()):
        raise AuditError(f"这台电脑没有可用的隔离环境，不能运行 AI 写的代码。{why}")
    said = check_exam(plan, history)
    original, commits = read_commits(plan, history)
    said += describe(plan, history, original, commits)
    said += table.about(plan) if plan.questions else []
    paid = any([key_for(one) for one in services(plan.model).values()] + [key_for(tool) for tool in plan.tools.values() if tool.get("key")])
    if paid and not budget and "budget" not in plan.model:
        said.append("注意：没有写花费上限。在计划的 model 里写上 prices 和 budget，快到上限时会自动停。")
    notes = []

    def note(text):
        tell(text)
        if text.startswith("注意"):
            notes.append(text.removeprefix("注意："))
    for line in said:
        note(line)
    files = [original]
    for commit in commits:
        files.append(apply(files[-1], commit["files"]))
    with TemporaryDirectory() as place:
        exam = Exam(plan, files, store, Path(place).resolve(), isolated, tell, budget)
        for line in exam.check_first():
            note(line)
        attempt, steps, whole, end, passed = _answer(exam, require, tell)
        versions = [_version(exam, 0, {"id": history.first, "title": "改动之前"}, None, Found())]
        versions += [_version(exam, i, commit, *steps[i]) for i, commit in enumerate(commits, 1)]
        good = [i for i, one in enumerate(versions) if one.right is not None]
        versions[good[-1]] = replace(versions[good[-1]], right=versions[0].right + whole.diff)  # 和整体那句话里的数对得上
        return Report(goal=plan.goal, metric=plan.metric, versions=tuple(versions), last=good[-1], whole=whole, stop=end, margin=plan.margin,
                      attempt=attempt, questions=exam.questions(),
                      fewer=added_lines(files[end.at], files[good[-1]]), dearer=exam.dearer(end.at, good[-1]), spent=exam.purse.spent,
                      notes=tuple(notes), require=require, passed=passed, history=store.history(exam.marks))


def _answer(exam, require, tell):
    """回答三个问题。返回 (第几次考, {第几个提交: (和哪一版比, 结果)}, 整体的结果, 停在哪, 达没达到要求)。"""
    last, attempt = len(exam.files) - 1, exam.store.attempt(exam.name, exam.marks)
    exam.ask(list(range(last + 1)), 0)
    if line := exam.foresee():
        tell(line)
    found, steps, whole, end = _compare(exam, attempt, tell)
    overall, passed = found.get(whole, Found(BROKEN, error=exam.broken(last))), None
    if require:  # 最后一版跑不起来，就谈不上达到要求
        passed = not exam.broken(last) and (overall.verdict == BETTER if require == "better" else overall.low > -exam.plan.margin)
    each = {new: (old, found[old, new]) for old, new in steps}
    return attempt, {i: each.get(i, (None, Found(BROKEN, error=exam.broken(i)))) for i in range(1, last + 1)}, overall, end, passed


def _compare(exam, attempt, tell):
    """每个提交和前一个能跑的版本比，最后一版和改动之前的比，再找停在哪。跑不起来的不占出错的机会，也不连累下一个。

    返回 ({(旧版, 新版): 结果}, 逐个提交的比较, 整体的比较, 停在哪)。
    """
    plan, store, alpha = exam.plan, exam.store, rate(attempt)
    usable = [version for version in range(len(exam.files)) if not exam.broken(version)]
    steps = list(zip(usable, usable[1:]))
    keys = {(old, new): digest_of(plan.rules, plan.batches, exam.marks, exam.ids[old], exam.ids[new]) for old, new in steps}
    known = {}
    for pair, key in keys.items():  # 以前考过的沿用当时的结论，不算新的机会
        if (kept := store.verdict(key)) and kept.pop("attempt") != attempt:
            known[pair] = Found(**kept)
    fresh, whole = [pair for pair in steps if pair not in known], (0, usable[-1])
    if len(steps) == 1:  # 只有一个能比的，前两个问题是同一个比较，机会合在一起
        todo = dict.fromkeys(fresh, alpha * (WHOLE + EACH))
    else:
        todo = {pair: alpha * EACH / len(fresh) for pair in fresh} | ({whole: alpha * WHOLE} if steps else {})
    watch(exam, todo, plan.batches, lambda pair, one: pair in keys and tell(f"第 {pair[1]} 个提交：{one.verdict}"), whole)
    end = stop(exam, len(exam.files) - 1, plan.batches, plan.margin, alpha * STOP)
    found = known | watch(exam, todo, plan.batches, free=True)
    if any(map(exam.broken, usable)):  # 有的做到一半才跑坏。就当它跑不了，别的重新比，答过的不用再答
        return _compare(exam, attempt, tell)
    for pair in fresh:
        store.keep_verdict(keys[pair], asdict(found[pair]) | {"attempt": attempt})
    return found, steps, whole, end


def _version(exam, version, commit, versus, found):
    """报告里的一版。各版答的批数不一样，正确率都用“和改动之前的在同样的题上差多少”来换算，放在一起才能比。"""
    files, rows, base = exam.files, exam.answered(version), exam.answered(0)
    slips = [row["errors"] for row in rows.values() if "errors" in row]
    points = [point for row in base.values() for point in row["items"].values()]
    return Version(
        commit=commit["id"], title=commit["title"], versus=versus, found=found,
        right=sum(points) / len(points) + (exam.ahead(version, 0) if version else 0) if rows and not exam.broken(version) else None,
        price=exam.each(version), dearer=exam.dearer(version, versus) if versus is not None and rows else None,
        lines=added_lines(files[version - 1], files[version]) if version else 0, diff=diff_text(files[version - 1], files[version]) if version else "",
        slips=f"有 {sum(one['count'] for one in slips)} 道题出错，算没答对：{explain(exam.plan, slips[0]['first'])}" if slips else "")


def _worth(plan, row):
    used = row.get("model")
    if not used:
        return 0
    return price(plan.model["prices"], used) if plan.model.get("prices") else used["input"] + used["output"]
