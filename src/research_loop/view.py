"""查看研究、由人决定是否采用。除了记下决定，都是只读。"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from shlex import quote
from shutil import which

from research_loop import study
from research_loop.campaign import Stage
from research_loop.commits import apply, diff_text
from research_loop.gate import price
from research_loop.journal import DEFAULT
from research_loop.lab import KEPT, listed
from research_loop.plan import code_id
from research_loop.record import recorder
from research_loop.runner import saved_answers
from research_loop.study import WAITING, StudyError, schedule
from research_loop.trouble import explain


def overview(journal, study_id):
    """每个想法改了什么、结果如何，以及最后的合并改动。只读。"""
    records = all_records(journal, study_id)
    start = records[0]["content"]
    plan, best = start["explore"], start["files"]
    ideas, kept, runs = {}, [], [r["content"] for r in records if r["stage"] == Stage.EXECUTION]
    calls, proofs, lean, stuck = [], {}, None, []
    for r in records:
        c = r["content"]
        if c.get("kind") == "idea":
            calls += c["calls"]
            files = apply(best, c["files"])
            ideas[c["index"]] = {"index": c["index"], "idea": c["idea"], "commit": c.get("commit"), "repaired": c["attempt"] > 1,
                                 "diff": diff_text(best, files), "files": files, "outcome": "进行中", "proof": None}
        elif c.get("kind") == "verdict":
            item = ideas[c["index"]]
            item |= {k: c[k] for k in ("outcome", "screen", "error")}
            if c["outcome"] == KEPT:
                best = item["files"]
                kept.append(item)
        elif c.get("kind") == "untangle":
            calls += c["calls"]
        elif c.get("kind") == "lean":
            stuck = c["stuck"]
            if c["gone"]:
                lean = {k: c[k] for k in ("gone", "stuck", "by_model")} | {
                    "gone_text": listed(kept[i - 1]["index"] + 1 for i in c["gone"]), "diff": diff_text(start["files"], c["files"]), "code": code_id(c["files"])}
        elif c.get("kind") == "proof":
            proofs[c["key"].removeprefix("proof-")] = {k: c.get(k) for k in ("proven", "verdict", "looks", "error")}
    costs, slips = _costs(plan, runs), _slips(plan, runs)
    for number, item in enumerate(kept, 1):
        item["proof"] = proofs.get(str(number))
        item["cost"] = costs.get(code_id(item["files"]))
        item["slips"] = slips.get(code_id(item["files"]))
    for item in ideas.values():
        if error := item.get("error") or (item["proof"] or {}).get("error"):
            item["why"] = explain(plan, error)
    # 末尾没有单独证实的改动可以整段去掉：去掉后就是复验过的上一版，不用重新拼代码。
    last = max((n for n, item in enumerate(kept, 1) if item["proof"] and item["proof"]["proven"]), default=0)
    proven_diff = diff_text(start["files"], kept[last - 1]["files"]) if 0 < last < len(kept) else None
    if lean:
        lean |= {"proof": proofs.get("lean"), "versus": proofs.get("lean-all"), "cost": costs.get(lean.pop("code"))}
    for item in ideas.values():
        del item["files"]
    end = conclusion_of(records)
    decision = next((r["content"] for r in records if r["stage"] == Stage.DECISION), None)
    view = {"study": study_id, "kind": "explore", "plan": plan, "isolated": start["isolated"],
            "audit": bool(start.get("commits")), "cost": costs.get(code_id(start["files"])), "slips": slips.get(code_id(start["files"])),
            "started": records[0]["created_at"], "look_at": schedule(plan), "ideas": list(ideas.values()),
            "status": decision["decision"] if decision else end["status"] if end else "没有跑完",
            "conclusion": end, "decision": decision, "diff": diff_text(start["files"], best),
            "proven_diff": lean["diff"] if lean else proven_diff, "lean": lean, "stuck": stuck,
            "unproven_tail": len(kept) - last if proven_diff and not lean else 0,
            "kept": len(kept), "proven": sum(bool(i["proof"] and i["proof"]["proven"]) for i in kept),
            "whole": proofs.get("all"),
            "runs": len(runs), "failed": sum(r["row"]["status"] != "ok" for r in runs),
            "run_seconds": round(sum(r["row"]["seconds"] for r in runs), 1), "model_calls": len(calls),
            "paid": round(saved_answers(journal, study_id).spent, 4) if plan.get("model") else 0,
            "tokens": sum(c["input_tokens"] + c["output_tokens"] for c in calls)}
    return view | {"take": take(journal, view)}


def _slips(plan, runs):
    """每版代码在没见过的题里有几道出错。出错的算没答对，要让用户知道，不然会以为是答得不好。"""
    out = {}
    for r in runs:
        if r["split"] == "test" and (found := r["row"].get("errors")):
            one = out.setdefault(r["code"], {"count": 0, "why": explain(plan, found["first"])})
            one["count"] += found["count"]
    return out


def _costs(plan, runs):
    """每版代码平均每道题问几次模型、用多少 token。只算没见过的题，答的题一样才能互相比。"""
    total = {}
    if not (plan.get("model") or {}).get("name"):  # 只算向量的不比：一道题只多算一两句话，知识库只算一次
        return total
    for r in runs:
        row = r["row"]
        if r["split"] == "test" and row.get("model") and row.get("items"):
            one = total.setdefault(r["code"], dict.fromkeys(("questions", "calls", "input", "cached", "output", "ranks"), 0))
            one["questions"] += len(row["items"])
            for name in ("calls", "input", "cached", "output", "ranks"):
                one[name] += row["model"].get(name, 0)  # 以前的记录里没有 ranks
    prices, out = plan["model"].get("prices"), {}
    for code, one in total.items():
        n = one.pop("questions")
        out[code] = {name: round(value / n, 2) for name, value in one.items() if name != "ranks"}
        if prices:  # 每千道题的价钱
            out[code]["price"] = round(1000 * price(prices, one) / n, 4)
    return out


def decide(journal, study_id, who, accept, reason):
    """人决定是否采用。只记录，不会改动用户的代码。"""
    if not who.strip() or not reason.strip():
        raise StudyError("要写明是谁、为什么")
    records = all_records(journal, study_id)
    end = conclusion_of(records)
    if end is None or end["status"] != WAITING:
        raise StudyError("现在没有等你确认的结果")
    if any(r["stage"] == Stage.DECISION for r in records):
        raise StudyError("已经确认过了")
    recorder(journal, study_id, records[-1]["id"])(
        Stage.DECISION, author="human", who=who.strip(), reason=reason.strip(),
        decision="采用" if accept else "不采用", conclusion=end["text"])


def all_records(journal, study_id):
    records = journal.list_artifacts(study_id)
    if not records or "explore" not in records[0]["content"]:
        raise StudyError(f"没有找到探索 {study_id}")
    return records


def conclusion_of(records):
    return next((r["content"] for r in records if r["content"].get("key") == "conclusion"), None)


# ---------- 两种研究共用的入口 ----------

def _is_explore(journal, study_id):
    records = journal.list_artifacts(study_id)
    return bool(records) and "explore" in records[0]["content"]


def any_overview(journal, study_id):
    view = (overview if _is_explore(journal, study_id) else study.overview)(journal, study_id)
    return view | {"again": f"{command(journal)} resume {study_id}"}


def command(journal):
    """在终端里照抄就能用的 research-loop。用 uv run 启动的、没激活环境的、记录换了地方的，写法都不一样。"""
    script = Path(sys.executable).with_name("research-loop")
    if "UV_RUN_RECURSION_DEPTH" in os.environ:
        name = "uv run research-loop"
    else:
        name = "research-loop" if which("research-loop") or not script.exists() else quote(os.path.relpath(script))
    return name if journal.path == DEFAULT else f"{name} --db {quote(str(journal.path))}"


def take(journal, view, saved=None):
    """取出全部改动、取出精简版各要敲哪几行。精简版已经另存成文件时，用 saved 写明在哪。"""
    if not (view["conclusion"] or {}).get("held"):
        return {"all": [], "lean": []}
    diff, folder = f"{command(journal)} diff", os.path.relpath(view["plan"]["folder"])
    git = "git" if folder == "." else f"git -C {quote(folder)}"
    if not view["audit"]:
        return {"all": [f"{diff} {view['study']} | {git} apply"],
                "lean": [f"{diff} --proven {view['study']} | {git} apply"] if view["proven_diff"] else []}
    # 先存补丁再切分支：这个工具自己也可能装在要切换的仓库里，一切就变回旧版了。用 && 连着，前一步没成就停下。
    patch = quote(str(saved or journal.path.with_name("lean.patch")))
    save = [] if saved else [f"{diff} --proven {view['study']} > {patch} &&"]
    return {"all": [], "lean": [*save, f"{git} switch -c lean {view['ideas'][0]['commit']}~1 &&", f"{git} apply < {patch}"] if view["lean"] else []}


def any_decide(journal, study_id, who, accept, reason):
    (decide if _is_explore(journal, study_id) else study.decide)(journal, study_id, who, accept, reason)


def list_studies(journal):
    """所有比较和探索。早期演示留下的记录不算。"""
    for item in journal.list_campaigns():
        records = journal.list_artifacts(item["id"])
        if records and {"plan", "explore"} & set(records[0]["content"]):
            yield item, any_overview(journal, item["id"])
