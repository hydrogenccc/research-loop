"""找改进：每个想法用固定的几批开发题快速比一下，更好就先留下，接着往上叠。"""

from __future__ import annotations

import time
from statistics import mean

from research_loop.campaign import Stage
from research_loop.gate import money, price
from research_loop.lab import BROKEN, COSTLY, DROPPED, KEPT, NO_ANSWER, REPEATED, shown
from research_loop.plan import code_id
from research_loop.propose import check_proposal
from research_loop.study import StudyError


def search(lab, original, propose):
    """反复提想法、改代码，初看更好就留下。返回每次留下后的完整代码，第一份是原来的。"""
    plan = lab.plan
    (base,), rows = lab.values((original,), "dev", range(plan["screen_seeds"]))
    for row in sorted(rows[0], key=lambda row: row["status"] == "ok")[:1]:  # 有没跑通的就先看它
        lab.check_first(row, "原来的代码")
    lab.tell(f"原来的代码：{plan['metric']} {shown(plan, mean(base)):.4g}")

    chain, tried, history = [original], {code_id(original)}, []
    for index in range(plan["ideas"]):
        afford = _afford(lab, chain, index) if plan["by_item"] and {"budget", "prices"} <= plan["model"].keys() else None
        if afford and afford["most"] < afford["now"]:
            lab.tell("剩下的钱要留给复验，不再找新的改动")
            break
        verdict, idea, used = _try(lab, propose, index, chain[-1], tried, history, afford)
        history.append({"想法": idea["idea"], "结果": verdict["outcome"],
                        **({"平均变化": round(verdict["screen"], 5)} if verdict["screen"] is not None else {}),
                        **({"错误": verdict["error"][-200:]} if verdict["error"] else {})})
        if verdict["outcome"] == KEPT:
            chain.append(used)
        lab.tell(f"{index + 1}. {idea['idea'][:60]}{'…' * (len(idea['idea']) > 60)}：{verdict['outcome']}")
    return chain


def _try(lab, propose, index, best, tried, history, afford=None):
    """处理一个想法，返回 (判定, 提案, 完整代码)。跑不起来或者太费钱时，让模型改一次。"""
    plan, broken, failed = lab.plan | ({"afford": afford} if afford else {}), None, BROKEN
    for attempt in (1, 2):
        def ask():
            calls, started, error = [], time.monotonic(), None
            try:
                notes = lab.notes(best)
                answer = propose(plan | {"notes": notes} if notes else plan, best, history, broken, calls.append)
                check_proposal(answer, best)
            except ValueError as problem:  # 格式一直不对只算这个想法作废，断网等故障要停下
                if plan.get("agent") and index == 0:  # 多半是没登录、没设密钥，别等到早上才发现一整晚都跑空了
                    raise StudyError(f"第一个想法就没有按要求交回来，先检查智能体能不能单独运行，再用 resume 接着跑。{problem}") from problem
                answer, error = {"idea": "（没有给出可用的改动）", "files": {}}, str(problem)
            # 模型常漏掉文件末尾的换行，补上，免得补丁里多出无关的改动。
            files = {name: text if text.endswith("\n") else text + "\n" for name, text in answer["files"].items()}
            # 修复稿沿用原来的想法，它自己的说明往往只讲修了哪里。
            return {"kind": "idea", "index": index, "attempt": attempt,
                    "idea": broken["idea"] if broken else answer["idea"], "files": files, "error": error, "base": code_id(best), "calls": calls,
                    "seconds": round(time.monotonic() - started, 3)}
        idea = lab.once(Stage.HYPOTHESES, f"idea-{index}-{attempt}", ask)
        files = best | idea["files"]

        def end(outcome, screen=None, error=None):
            return lab.once(Stage.ANALYSIS, f"verdict-{index}", lambda: {
                "kind": "verdict", "index": index, "outcome": outcome, "code": code_id(files), "screen": screen,
                "error": error}), idea, files
        if idea["error"]:
            return end(NO_ANSWER, error=idea["error"])
        if code_id(files) in tried:
            return end(failed, error=broken["error"]) if broken else end(REPEATED)
        tried.add(code_id(files))
        (new, old), rows = lab.values((files, best), "dev", range(plan["screen_seeds"]))
        error, failed, change = next((r["error"] for r in rows[0] if r["status"] != "ok"), None), BROKEN, None
        if error is None:
            change = mean(new) - mean(old)
            if change <= 0 or not afford or (cost := _price(lab, files)) <= afford["most"]:
                return end(KEPT if change > 0 else DROPPED, change)
            error, failed = f"太费钱，每千题约花 {money(cost)}，上限是 {money(afford['most'])}。请换省钱的做法，比如缩短提示词、少问几次", COSTLY
        if attempt == 2:
            return end(failed, change, error)
        broken = {"idea": idea["idea"], "files": idea["files"], "error": error}


def _price(lab, files):
    """这版代码在开发题上，每千题问模型花多少钱。"""
    row = lab.done[code_id(files), "dev", 0]
    return 1000 * price(lab.plan["model"]["prices"], row["model"]) / len(row["items"])


def _afford(lab, chain, index):
    """每千题现在花多少、改完后最多花多少。再贵，剩下的钱就不够试完想法、再把留下的每一版复验完。

    AI 会用烧钱的办法涨分，比如把几百条示例全塞进提示词。不先算好，就会跑到一半没钱，什么结论也没有。
    """
    plan = lab.plan

    def make():
        dev = len(lab.done[code_id(chain[0]), "dev", 0]["items"])
        proof, lean = plan["shares"][1:] if "shares" in plan else (dev * plan["test_seeds"], dev * plan["lean_seeds"])
        prices, left = [_price(lab, files) for files in chain], plan["ideas"] - index
        again = max(row.get("model", {}).get("vectors", 0) for row in lab.done.values())  # 每个想法都可能换一种切法，把知识库重新算一遍向量
        have = 1000 * (plan["model"]["budget"] - lab.answers.spent - again * left) - sum(prices) * proof - prices[0] * lean
        return {"kind": "afford", "now": prices[-1], "most": have / ((left + 1) * dev + proof + 2 * lean)}  # 做出精简版，还要用开发题看它坏没坏
    found = lab.kept.get(f"afford-{index}") or make()
    if found["most"] < found["now"] and len(chain) == 1:
        raise OSError(f"上限 {money(plan['model']['budget'])} 不够：现在的代码每千题约花 {money(found['now'])}，剩下的钱连一个改动都复验不完。"
                      "请在 resume 后面用 --budget 写一个更高的上限，或者减少题目")
    return lab.once(Stage.ANALYSIS, f"afford-{index}", lambda: found)  # 记下来，续跑时才会做同样的决定
