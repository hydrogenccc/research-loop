"""带记录的实验室：同一份代码、同一批题只跑一次，中断后从记录里接着用。"""

from __future__ import annotations

import math
from concurrent.futures import ThreadPoolExecutor, as_completed

from research_loop.campaign import Stage
from research_loop.plan import code_id
from research_loop.record import recorder
from research_loop.runner import run_once, saved_answers
from research_loop.study import StudyError
from research_loop.trouble import explain

ERROR_RATE = 0.05  # 证实的结论里，出现任何一个假改进的概率上限
CONFIRM_START = 10_000  # 复验种子从这里开始，不和探索时用过的重复
HEADROOM = 0.7  # 探索时新代码只能用时限的七成，免得留下的改动到复验时才超时，连累其他改动
KEPT, DROPPED = "先留下", "没有更好"
BROKEN, COSTLY, REPEATED, NO_ANSWER = "运行失败", "太费钱", "和试过的一样", "没有给出可用的改动"
BETTER, WORSE, UNSURE = "真有用", "变差了", "看不出"  # 按题复验后的三种说法


class Lab:
    """带记录的实验室：同一份代码、同一个种子只跑一次，中断后从记录里接着用。"""

    def __init__(self, plan, journal, study_id, records, isolated=True, tell=lambda text: None):
        self.plan, self.isolated, self.tell = plan, isolated, tell
        # 问过模型的话存在记录旁边，中断后接着跑，已经付过钱的不再问。
        self.answers = saved_answers(journal, study_id, plan["model"].get("budget", math.inf)) if plan.get("model") else None
        self.save = recorder(journal, study_id, records[-1]["id"])
        self.original = code_id(records[0]["content"]["files"]) if "files" in records[0]["content"] else None
        self.unit = "提交" if records[0]["content"].get("commits") else "改动"
        self.done, self.kept = {}, {}
        for r in records:
            c = r["content"]
            if r["stage"] == Stage.EXECUTION:
                self.done[c["code"], c["split"], c["seed"]] = c["row"]
            elif "key" in c:
                self.kept[c["key"]] = c

    def once(self, stage, key, make):
        """某一步只做一次。已有记录就直接用，保证续跑走同一条路。"""
        if key not in self.kept:
            content = make() | {"key": key}
            self.save(stage, **content)
            self.kept[key] = content
        return self.kept[key]

    def _store(self, key, row):
        if key not in self.done:
            self.done[key] = row
            self.save(Stage.EXECUTION, code=key[0], split=key[1], seed=key[2], row=row)

    def _run(self, key, files):
        extra = (self.answers,) if self.answers else ()
        return run_once(self._limits(key), files, *key[1:], self.isolated, *extra)

    def values(self, versions, split, seeds):
        """并行跑几份代码在几个种子上的结果。返回每份代码的结果列表，已按方向换算成越大越好。"""
        seeds = list(seeds)
        jobs = {(code_id(files), split, seed): files for files in versions for seed in seeds}
        todo = {key: files for key, files in jobs.items() if key not in self.done}
        with ThreadPoolExecutor(min(self.plan["workers"], len(todo) or 1)) as pool:
            running = {pool.submit(self._run, key, files): key for key, files in todo.items()}
            try:
                for future in as_completed(running):
                    self._store(running[future], future.result())
            except BaseException:  # 不再开新的；已经在跑的等它跑完也记下来，钱已经花了
                pool.shutdown(cancel_futures=True)
                for future, key in running.items():
                    if not future.cancelled() and not future.exception():
                        self._store(key, future.result())
                raise
        sign = -1 if self.plan["lower_is_better"] else 1
        rows = [[self.done[code_id(files), split, seed] for seed in seeds] for files in versions]
        return [[None if r["value"] is None else sign * r["value"] for r in line] for line in rows], rows

    def _limits(self, key):
        code, split, seed = key
        if split != "dev" or seed >= CONFIRM_START or code == self.original:
            return self.plan
        return self.plan | {"timeout": self.plan["timeout"] * HEADROOM}

    def check_first(self, row, name):
        """最早那一版的第一次运行。它有问题，后面的比较就没有意义，所以早点说，免得白跑一晚上。"""
        if row["status"] != "ok":
            raise StudyError(f"{name}就跑不起来，没法比较。{explain(self.plan, row['error'])}")
        if row.get("over"):
            raise StudyError(f"{name}就把每次运行能问的 {self.plan['model']['calls']} 次模型用完了，后面的题没问到。请在计划的 model 里把 calls 写大一些")
        if row.get("blank"):
            self.tell(f"注意：{name}有 {row['blank']} 次提问得到空的回答：模型先思考，还没开口就用完了回答的长度。请把 max_tokens 写大，"
                      '或者关掉思考，DeepSeek 是在计划的 model 里写 "options": {"thinking": {"type": "disabled"}}')
        if "sample" in row:
            self.tell(f"注意：{name}一道题也没答对。要是答案的写法对不上，后面的结论就没有意义。比如 {row['sample']}")
        elif "errors" in row:
            self.tell(f"注意：{name}有 {row['errors']['count']} 道题出错，算没答对。{explain(self.plan, row['errors']['first'])}")

    def which(self, steps):
        """第几个，给人看的。steps 按留下的顺序数；人看到的列表按想法的先后编号，没留下的也占一个号，所以要换算。"""
        numbers = [v["index"] + 1 for v in self.kept.values() if v.get("kind") == "verdict" and v["outcome"] == KEPT]
        return listed(numbers[i - 1] for i in steps)

    def notes(self, files):
        """这版代码在开发题上的情况，由打分程序写。只有开发题的能给提想法的一方看。"""
        rows = [self.done.get((code_id(files), "dev", seed), {}) for seed in range(self.plan["screen_seeds"])]
        return "\n".join(r["notes"] for r in rows if r.get("notes"))


def listed(numbers):
    """“2、4”或者“2～30”：连着三个以上就只写头尾。"""
    out = []
    for n in numbers:
        if out and out[-1][1] == n - 1:
            out[-1][1] = n
        else:
            out.append([n, n])
    return "、".join(str(a) if a == b else f"{a}、{b}" if b == a + 1 else f"{a}～{b}" for a, b in out)


def named(metric):
    """英文的指标名后面接中文时空一格。"""
    return metric + " " * metric[-1].isascii()


def shown(plan, value):
    return -value if plan["lower_is_better"] else value
