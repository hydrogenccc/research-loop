"""按随机种子复验：训练一次会同时影响所有题，不能按题算，所以换一批没用过的种子重跑。"""

from __future__ import annotations

import math
from statistics import mean

from research_loop.campaign import Stage
from research_loop.check import interval, t_quantile
from research_loop.lab import CONFIRM_START, ERROR_RATE, named, shown
from research_loop.study import WAITING, schedule

TEST_START = 90_000_000  # 封存的测试集用的种子
HOPE = 0.5  # 乐观程度，见 _hopeless


def confirm(lab, chain):
    """先比较最后的代码和原来的代码；证实了，再把每个留下的改动和它的前一版比。

    整体没有证实就不再往下比。这样两层加起来，出现任何假改进的概率仍不超过 ERROR_RATE。
    """
    looks, seeds = schedule(lab.plan), [CONFIRM_START + i for i in range(lab.plan["max_seeds"])]

    def test(key, new, old, tests):
        def make():
            better, seen, error = _compare(lab, new, old, seeds, strictness(len(looks), tests))
            return {"kind": "proof", "proven": better, "looks": seen, "error": error}
        return lab.once(Stage.ANALYSIS, key, make)

    whole = test("proof-all", chain[-1], chain[0], 1)
    lab.tell("整体" + ("得到证实" if whole["proven"] else "没有得到证实"))
    if whole["proven"] and lab.plan.get("prove_each", True):
        if len(chain) == 2:  # 只有一个改动时，它就是整体
            lab.once(Stage.ANALYSIS, "proof-1", lambda: {k: whole[k] for k in ("kind", "proven", "looks", "error")})
        else:
            for i in range(1, len(chain)):
                step = test(f"proof-{i}", chain[i], chain[i - 1], len(chain) - 1)
                lab.tell(f"第 {lab.which([i])} 个{lab.unit}：" + ("单独得到证实" if step["proven"] else "没有单独证实"))
    return whole


def strictness(looks, tests):
    """把允许的错误率平分给每个比较和每次查看，返回 interval() 用的倍数。"""
    return 0.025 / (ERROR_RATE / tests / looks)


def _compare(lab, new, old, seeds, looks):
    """逐次查看，返回 (是否更好, 每次查看的结果, 失败原因)。"""
    points, seen = schedule(lab.plan), []
    for point in points:
        (a, b), rows = lab.values((new, old), "dev", seeds[:point])
        error = next((r["error"] for r in rows[0] + rows[1] if r["status"] != "ok"), None)
        if error:
            return False, seen, error
        diff, low, high = interval(a, b, True, looks)
        seen.append({"seeds": point, "diff": diff, "low": low, "high": high, "level": round(100 - 5 / looks, 3)})
        if low > 0:
            return True, seen, None
        if diff <= 0 or _hopeless(diff, high - diff, point, points[-1], looks):
            break  # 提前放弃只会少报，不会增加假改进
    return False, seen, None


def _hopeless(diff, margin, seeds, most, looks):
    """真实差距就算比目前看到的大一些（HOPE 倍标准误），跑满种子也证实不了。"""
    def quantile(n):
        return t_quantile(1 - 0.025 / looks, n - 1)
    error = margin / quantile(seeds)
    return diff + HOPE * error < quantile(most) * error * math.sqrt(seeds / most)


def finish(lab, chain, proof):
    """整体证实后才打开封存的测试集，只比较原来的代码和最后的代码。"""
    plan, kept, commits = lab.plan, len(chain) - 1, lab.unit == "提交"
    if not kept:
        return {"kind": "conclusion", "status": "没有找到改进", "test": None,
                "text": "没有找到更好的改动，测试集没有打开。"}
    if not proof["proven"]:
        why = f"复验时运行失败：{proof['error']}" if proof["error"] else "换一批种子后看不出优势"
        return {"kind": "conclusion", "status": "没有找到改进", "test": None,
                "text": (f"复验了 {kept} 个提交，" if commits else f"探索时留下了 {kept} 个看起来更好的改动，")
                + f"但{why}，不建议采用。测试集没有打开。"}
    steps = [lab.kept[f"proof-{i}"]["proven"] for i in range(1, kept + 1) if f"proof-{i}" in lab.kept]
    head = f"{'复验了' if commits else '留下'} {kept} 个{lab.unit}，整体改进得到证实，" + (
        f"其中 {sum(steps)} 个单独得到证实。" if steps else "没有逐个复验。")
    (new, old), rows = lab.values((chain[-1], chain[0]), "test", range(TEST_START, TEST_START + plan["test_seeds"]))
    error = next((r["error"] for r in rows[0] + rows[1] if r["status"] != "ok"), None)
    if error:
        return {"kind": "conclusion", "status": WAITING, "held": False, "test": None, "error": error,
                "text": head + "但在封存的测试集上运行失败，不能确认效果。"}
    diff, low, high = interval(new, old, True)
    held, same = low > 0, len({round(a - b, 12) for a, b in zip(new, old)}) == 1
    return {"kind": "conclusion", "status": WAITING, "held": held,
            "text": head + f"封存的测试集上，{named(plan['metric'])}从 {shown(plan, mean(old)):.4g} 变为 "
            f"{shown(plan, mean(new)):.4g}，优势 {diff:+.4g}，95% 区间 {low:+.4g} 至 {high:+.4g}。"
            + ("在没见过的数据上仍然成立。" if held else "在没见过的数据上不能确认有改进，建议不要采用。")
            + ("注意：每次的差距都一样，说明代码不受种子和训练数据影响；上面的区间没有反映换一批考题会怎样。" if same else "")
            + (f"注意：这份测试集之前已经打开过 {lab.opened} 次，这个结果要打折扣，最好换一份新的测试数据。" if lab.opened else ""),
            "opened_before": lab.opened,
            "test": {"old": shown(plan, mean(old)), "new": shown(plan, mean(new)), "diff": diff, "low": low,
                     "high": high, "seeds": plan["test_seeds"]}}
