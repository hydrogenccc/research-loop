"""按题复验：换没见过的题，标出每个改动是不是真有用，再把没用的去掉、做成精简版。检验的规则在 evidence.py。"""

from __future__ import annotations

from statistics import mean

from research_loop.campaign import Stage
from research_loop.commits import diff_text, undo
from research_loop.evidence import bounds, hopeless
from research_loop.gate import money, price
from research_loop.lab import BETTER, BROKEN, ERROR_RATE, KEPT, UNSURE, WORSE, named
from research_loop.propose import check_proposal
from research_loop.study import WAITING, StudyError


def prove(lab, chain):
    """按题复验：整体和每个留下的改动。"""
    last = len(chain) - 1
    pairs = {"all": (0, last)}
    if last > 1 and lab.plan["prove_each"]:
        pairs |= {str(i): (i - 1, i) for i in range(1, last + 1)}
    if any(f"proof-{name}" not in lab.kept for name in pairs):
        found = watch(lab, chain, pairs, range(lab.plan["test_seeds"]))
        if last == 1:  # 只有一个改动时，它就是整体
            found["1"] = found["all"]
        for name, one in found.items():
            lab.once(Stage.ANALYSIS, f"proof-{name}", lambda: one)
            lab.tell(("整体" if name == "all" else f"第 {lab.which([int(name)])} 个{lab.unit}") + f"：{one['verdict']}")
    return lab.kept["proof-all"]


def watch(lab, versions, pairs, batches, full=()):
    """每版代码答同样的没见过的题，一批一批地加，直到每个比较都有结论，或者题用完。

    pairs 是 {名字: (旧版, 新版)}，平分 ERROR_RATE，所以这些结论同时成立的把握是 95%。batches 开跑前就定好，看了结果不能再加。
    full 里的比较要看差多少，不只是分好坏，所以总是做完所有题。
    """
    alpha, sign = ERROR_RATE / len(pairs), -1 if lab.plan["lower_is_better"] else 1
    found = {name: {"verdict": None, "looks": [], "error": None} for name in pairs}
    gaps, most = {name: [] for name in pairs}, len(batches)
    for count, batch in enumerate(batches, 1):
        need = sorted({v for name, pair in pairs.items() if found[name]["verdict"] is None for v in pair})
        if not need:
            break
        _, rows = lab.values([versions[v] for v in need], "test", [batch])
        row = {version: line[0] for version, line in zip(need, rows)}
        if count == 1:
            _warn_if_short(lab, row.values(), most - 1)
        for name, (old, new) in pairs.items():
            one = found[name]
            if old not in row or new not in row or one["error"]:
                continue
            if error := row[new].get("error") or row[old].get("error"):
                one["error"], verdict = error, BROKEN
            else:
                a, b = row[new]["items"], row[old]["items"]
                if set(a) != set(b):
                    raise StudyError("两版代码在同一批里答的题不一样，不能比较。同一个种子必须出同样的题")
                gaps[name] += [round(sign * (a[item] - b[item]), 9) for item in b]
                diff, low, high = bounds(gaps[name], alpha, done=count == most)
                if one["looks"]:  # 每次看到的区间同时成立，所以取交集，只会越来越窄
                    was = one["looks"][-1]
                    if max(low, was["low"]) <= min(high, was["high"]):
                        low, high = max(low, was["low"]), min(high, was["high"])
                one["looks"].append({"items": len(gaps[name]), "changed": sum(1 for g in gaps[name] if g), "diff": diff, "low": low, "high": high,
                                     "level": round(100 - 100 * alpha, 3)})
                early = name not in full and count >= 3 and hopeless(gaps[name], alpha, len(gaps[name]) / count * most)
                verdict = (None if name in full and count < most else
                           BETTER if low > 0 else WORSE if high < 0 else UNSURE if early or count == most else None)
            # 停了以后，别的比较还在加题，白得的结果接着用：区间会更窄，先前看不到希望的也可能认出来。
            if one["verdict"] in (None, UNSURE):
                one["verdict"] = verdict
    return {name: {"kind": "proof", "proven": one["verdict"] == BETTER} | one for name, one in found.items()}


def _warn_if_short(lab, rows, left):
    """第一批答完，就能估出其余的还要花多少。不够就提前说，免得做到一半才停。"""
    model = lab.plan.get("model") or {}
    if {"budget", "prices"} <= model.keys():
        need = left * sum(price(model["prices"], row["model"]) for row in rows if row.get("model"))
        have = model["budget"] - lab.answers.spent
        if need > have:
            lab.tell(f"注意：题全部答完最多还要花约 {money(need)}，上限只剩 {money(have)}，可能做到一半就停。停下后可以用 resume --budget 提高上限接着跑")


def lean(lab, chain, propose):
    """只留真有用的改动，做成精简版，再换一批新题，和原来的、全部留下的各比一次。

    去掉哪些是看着前一批题定的，所以必须换新题，不然精简版会占便宜。程序拆不开的，有 propose 就让模型拆。
    """
    plan = lab.plan
    steps = {i: lab.kept.get(f"proof-{i}") for i in range(1, len(chain))}
    if not plan["lean_seeds"] or not all(steps.values()) or not any(s["proven"] for s in steps.values()):
        return

    def remove(careful=False):
        files, gone, stuck = chain[-1], [], []
        for i in sorted(steps, reverse=True):  # 从后往前去，前面的才不会被后面的挡住
            if not steps[i]["proven"]:
                less = undo(files, chain[i], chain[i - 1])
                if less and careful and _broken(lab, less, files):
                    less = None
                files = less or files
                (gone if less else stuck).insert(0, i)
        return files, gone, stuck

    def make():
        (files, gone, stuck), by_model = remove(), []
        if gone and _broken(lab, files, chain[0]):  # 文字上去得掉，别处却还在用它。逐个去，去掉哪个会坏就留着哪个
            files, gone, stuck = remove(careful=True)
        if stuck and propose:
            split = _untangle(lab, chain, files, stuck, [i for i in steps if steps[i]["proven"]], propose)
            if split:
                files, gone, stuck, by_model = split, sorted(gone + stuck), [], stuck
        return {"kind": "lean", "files": files, "gone": gone, "stuck": stuck, "by_model": by_model}
    made = lab.once(Stage.HYPOTHESES, "lean", make)
    if not made["gone"]:
        return
    if "proof-lean" not in lab.kept or "proof-lean-all" not in lab.kept:
        first = plan["test_seeds"]
        found = watch(lab, [chain[0], chain[-1], made["files"]], {"lean": (0, 2), "lean-all": (1, 2)},
                       range(first, first + plan["lean_seeds"]), full=("lean", "lean-all"))
        for name, one in found.items():
            lab.once(Stage.ANALYSIS, f"proof-{name}", lambda: one)
    lab.tell(f"精简版去掉了第 {lab.which(made['gone'])} 个{lab.unit}，和原来的比：{lab.kept['proof-lean']['verdict']}")


def _broken(lab, files, than):
    """去掉几步以后，代码是不是坏了。没坏返回 None，坏了返回原因。

    坏了不一定报错退出：有的程序会把每道题的错误吞掉，看着正常跑完，其实一道也没答对。所以还要和 than 在开发题上比一次。
    去掉的都是没证实的改动，本来就不该明显变差。最后复验用的是没动过的新题，不受影响。
    """
    _, (new, old) = lab.values((files, than), "dev", range(lab.plan["screen_seeds"]))
    if error := next((row["error"] for row in new if row["status"] != "ok"), None):
        return error
    if any(row["status"] != "ok" for row in old):
        return None
    sign = -1 if lab.plan["lower_is_better"] else 1
    gaps = [round(sign * (a["items"][item] - b["items"][item]), 9) for a, b in zip(new, old) for item in b["items"]]
    if bounds(gaps, ERROR_RATE, done=True)[2] >= 0:
        return None
    first = next((f"第一个报错：{row['errors']['first']}" for row in new if "errors" in row), "")
    return (f"能运行，但是 {len(gaps)} 道题的平均得分从 {mean(row['value'] for row in old):.3g} 掉到了 {mean(row['value'] for row in new):.3g}。"
            f"多半是拆坏了，比如还在用已经去掉的函数。{first}")


def _untangle(lab, chain, files, drop, keep, propose):
    """让模型从 files 里去掉 drop 这几步，留下 keep。拆得对不对不用相信它，后面会换新题检验。拆不成返回 None。"""
    titles = [lab.kept[f"idea-{v['index']}-1"]["idea"] for v in lab.kept.values()
              if v.get("kind") == "verdict" and v["outcome"] == KEPT]

    def about(steps):
        return [{"说明": titles[i - 1], "补丁": diff_text(chain[i - 1], chain[i])} for i in steps]
    plan, broken = lab.plan | {"remove": {"drop": about(drop), "keep": about(keep)}}, None
    # 只把要去掉的那几步动过的文件给它
    given = {name: text for name, text in files.items() if any(chain[i - 1].get(name) != chain[i].get(name) for i in drop)}
    for attempt in (1, 2):
        def ask():
            calls, error = [], None
            try:
                answer = propose(plan, given, [], broken, calls.append)
                check_proposal(answer, given)
            except ValueError as problem:
                answer, error = {"idea": "", "files": {}}, str(problem)
            made = {name: text if text.endswith("\n") else text + "\n" for name, text in answer["files"].items()}
            return {"kind": "untangle", "idea": answer["idea"], "files": made, "error": error, "calls": calls}
        answer = lab.once(Stage.HYPOTHESES, f"untangle-{attempt}", ask)
        new = files | answer["files"]
        if answer["error"] or new == files:
            return None
        if not (error := _broken(lab, new, chain[0])):
            return new
        broken = {"idea": answer["idea"], "files": answer["files"], "error": error}
    return None


def _averages(lab, versions, batches):
    _, rows = lab.values(versions, "test", batches)
    return [mean(x for r in line for x in r["items"].values()) for line in rows]


def report(lab, chain):
    """按题复验的结论。复验用的就是封存的题，所以不用再另开测试集。"""
    plan, whole, changes, unit = lab.plan, lab.kept["proof-all"], len(chain) - 1, lab.unit
    commits = unit == "提交"
    verdicts = [lab.kept[f"proof-{i}"]["verdict"] for i in range(1, changes + 1) if f"proof-{i}" in lab.kept]
    head = f"复验了 {changes} 个提交。" if commits else f"留下 {changes} 个改动。"
    each = "逐个看：" + "，".join(f"{verdicts.count(v)} 个{v}" for v in (BETTER, WORSE, UNSURE, BROKEN) if v in verdicts) + "。"
    lean, checked = lab.kept.get("lean"), lab.kept.get("proof-lean")
    held = bool(checked and checked["proven"]) or whole["proven"]
    done = "复验完了" if commits else WAITING if held else "没有找到改进"
    if not whole["looks"]:
        return {"kind": "conclusion", "status": done, "held": held, "test": None, "error": whole["error"],
                "text": f"{head}在没见过的题上运行失败，不能确认整体效果。{each if verdicts else ''}"}
    look = whole["looks"][-1]
    new, old = _averages(lab, (chain[-1], chain[0]), range(len(whole["looks"])))
    said = {BETTER: "整体确实更好", WORSE: "整体反而变差了", UNSURE: "整体看不出差别", BROKEN: "之后运行失败，整体不能确认"}[whole["verdict"]]
    text = (f"{head}在 {look['items']} 道没见过的题上，{named(plan['metric'])}从 {old:.4g} 变为 {new:.4g}，"
            f"优势 {look['diff']:+.4g}，区间 {look['low']:+.4g} 至 {look['high']:+.4g}，{said}。" + (each if verdicts else "")
            + "这些结论同时成立的把握是 95%。")
    if new == old == 0:
        text += "改前改后都一道没答对，多半是答案的写法和标准答案对不上，这次复验说明不了什么。"
    if checked and checked["looks"]:
        versus = lab.kept["proof-lean-all"]
        a, b = checked["looks"][-1], versus["looks"][-1]
        text += (f"\n精简版去掉了第 {lab.which(lean['gone'])} 个{unit}。换 {b['items']} 道新题再验：比原来 {a['diff']:+.4g}"
                 f"（{a['low']:+.4g} 至 {a['high']:+.4g}），比全部留下 {b['diff']:+.4g}（{b['low']:+.4g} 至 {b['high']:+.4g}），"
                 "这两个结论另算，同时成立的把握也是 95%。")
        if lean["by_model"]:
            text += f"第 {lab.which(lean['by_model'])} 个和别的改动缠在一起，是让模型拆开的。"
        if versus["verdict"] == WORSE:
            text += "精简版明显不如全部留下，说明去掉的里面有真有用的，建议全部留下。"
    if lean and lean["stuck"]:
        text += f"第 {lab.which(lean['stuck'])} 个{unit}和别的改动缠在一起，没法自动去掉。"
    if not commits and not held:
        text += "不建议采用。"
    if lab.opened:
        text += f"注意：这些题之前已经用过 {lab.opened} 次，结果要打折扣，最好换一批新题。"
    return {"kind": "conclusion", "status": done, "held": held, "opened_before": lab.opened, "text": text,
            "test": {"old": old, "new": new, "diff": look["diff"], "low": look["low"], "high": look["high"],
                     "items": look["items"]}}
