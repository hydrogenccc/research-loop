"""换新题以后回答三个问题：整体真的变好了吗，哪几处真有用，停在哪一版就够了。单次比较怎么算证据，在 evidence.py。

三个问题共用一份允许出错的机会，所以一份报告里的判断和范围，同时都对的把握是 95%。整体拿 2 成，逐处一起拿 6 成，停在哪拿 2 成。
怎么分、为什么不用更复杂的办法，是拿 17 组真实记录比出来的，见 evaluation/CHOICES.md。

这里只管判断，不管代码怎么跑。exam 是考场：exam.ask(哪几版, 第几批) 返回 {版: {题号: 得分}}，跑不起来的那一版是报错的文字；
exam.have(版, 第几批) 说这一批答过没有；exam.broken(版) 说它是不是跑坏过。第 0 版是改动之前的，往后每个提交一版。
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from research_loop import AuditError
from research_loop.evidence import bounds, hopeless, outlook

RATE = 0.05  # 一份报告里出现任何一个错误判断的机会
WHOLE, EACH, STOP = 0.2, 0.6, 0.2
BETTER, WORSE, UNSURE, BROKEN = "真有用", "变差了", "看不出", "跑不了"


def rate(attempt):
    """同一批题考第几次，允许出错的机会是多少。

    第一次是 5%。改一改再来考的，从第 2 次起加在一起也不超过 5%：第 2 次 2.5%，第 3 次 0.83%，第 4 次 0.42%……
    所以靠反复提交碰运气没有用。
    """
    return RATE if attempt == 1 else RATE / (attempt * (attempt - 1))


@dataclass(frozen=True)
class Found:
    """两版比出来的结果。verdict 是空的，表示还没有结论。"""

    verdict: str = ""
    diff: float = 0.0  # 新的比旧的高多少
    low: float = -1.0
    high: float = 1.0
    items: int = 0  # 比了几道题
    changed: int = 0  # 其中几道的得分变了
    error: str = ""


@dataclass(frozen=True)
class Stop:
    """停在第几版就够了。"""

    at: int
    most: float = 0.0  # 能证明后面的每一版，最多比它好多少。不会超过 margin
    gap: float = 0.0  # 实际答下来，后面最好的那一版比它高多少
    risk: float = 0.0  # 再往前一版，最多可能差多少。前面没有了就是 0
    sure: bool = True  # 为什么不能再往前：True 是明摆着差得多，False 是题不够多、说不准


def watch(exam, pairs, batches, tell=lambda pair, found: None, whole=None, free=False):
    """每一版答同样的没见过的题，一批一批地加，直到每个比较都有结论，或者题用完。

    pairs 是 {(旧版, 新版): 允许出错的机会}。一共几批开跑前就定好，看了结果不能再加。有了结论就用 tell 说一声。
    whole 是最要紧的那个比较，有了结论也答到最后：它要说清到底好了多少，范围窄才有用。
    free 是不另外答题，只把手上有的都算进去：为别的比较答的题，白得的也能让范围更窄。
    """
    found, gaps = {pair: Found() for pair in pairs}, {pair: [] for pair in pairs}
    for count in range(1, batches + 1):
        need = {version for pair, one in found.items() if not one.verdict or not one.error and (free or pair == whole) for version in pair}
        need = sorted(version for version in need if not free or exam.have(version, count - 1))
        if not need:
            break
        got = exam.ask(need, count - 1)
        for pair, alpha in pairs.items():
            one, (old, new) = found[pair], pair
            if one.error or old not in got or new not in got:
                continue
            if isinstance(got[new], str):  # 新的跑坏了，先前看着再好也不算
                now = replace(one, verdict=BROKEN, error=got[new])
            elif isinstance(got[old], str):  # 旧的跑坏了，不能怪新的，先前看到多少算多少
                now = replace(one, verdict=one.verdict or UNSURE, error=f"比到一半，前一版跑坏了：{got[old]}")
            else:
                gaps[pair] += _gaps(got[new], got[old])
                diff, low, high = bounds(gaps[pair], alpha, done=count == batches)
                # 每次看到的范围同时成立，所以取交集，只会越来越窄
                low, high = (max(low, one.low), min(high, one.high)) if max(low, one.low) <= min(high, one.high) else (low, high)
                early = count >= 3 and hopeless(gaps[pair], alpha, len(gaps[pair]) / count * batches)
                verdict = BETTER if low > 0 else WORSE if high < 0 else UNSURE if early or count == batches else ""
                # 停了以后，别的比较还在加题，白得的结果接着用：范围会更窄，先前看不到希望的也可能认出来
                now = Found(one.verdict if one.verdict in (BETTER, WORSE) else verdict or one.verdict,
                            diff, low, high, len(gaps[pair]), sum(1 for gap in gaps[pair] if gap))
            found[pair] = now
            if now.verdict != one.verdict:
                tell(pair, now)
    return found


def stop(exam, last, batches, margin, alpha):
    """从最早的一版找起，第一个能证明“后面的每一版都最多比它好 margin”的，就停在那里。都证明不了，就是最后一版。

    出错的机会平分给每一版，所以中间夹着变差的版本也不碍事。从后往前一版一版地退，遇到它就卡住了。跑不起来的跳过去。
    """
    exam.ask(list(range(last + 1)), 0)
    usable, risk, sure = [version for version in range(last + 1) if not exam.broken(version)], 0.0, True
    for version in usable[:-1]:
        later = [other for other in usable if other > version and not exam.broken(other)]
        low, gap, clear = nearly(exam, version, later, batches, margin, alpha / (len(usable) - 1))
        if exam.broken(version):  # 做到一半才跑坏
            continue
        if low > -margin:
            return Stop(version, max(-low, 0.0), max(gap, 0.0), risk, sure)
        risk, sure = -low, clear
    return Stop(next((version for version in reversed(usable) if not exam.broken(version)), last), risk=risk, sure=sure)


def nearly(exam, version, others, batches, margin, alpha):
    """能不能证明这一版比那几版都最多差 margin。能证明了，或者没希望证明，就提前停。

    返回 (差距的下限, 实际比最好的那版低多少, 为什么没证明：True 是明摆着差得多，False 是题不够)。下限比 -margin 高，就是证明了。
    """
    gaps, low, sure = {other: [] for other in others}, 0.0, True
    for count in range(1, batches + 1):
        got = exam.ask([version, *gaps], count - 1) if gaps else {}
        for other in [other for other in gaps if isinstance(got[other], str)]:  # 那一版做到一半跑坏了，不用再和它比
            del gaps[other]
        if not gaps or isinstance(got[version], str):
            break
        for other, rows in gaps.items():
            rows += _gaps(got[version], got[other])
        if count < batches and all(exam.have(one, count) for one in (version, *gaps)):
            continue  # 答过的题先都用上，再看要不要加题
        # 只关心最多差多少，不关心最多好多少，所以一份出错的机会全给下限
        seen = [bounds(rows, 2 * alpha, done=count == batches) for rows in gaps.values()]
        low, sure = min(one[1] for one in seen), any(one[2] < -margin for one in seen)
        if low > -margin or any(outlook(rows, 2 * alpha, len(rows) / count * batches)[0] < -margin for rows in gaps.values()):
            break
    return low, max((-sum(rows) / len(rows) for rows in gaps.values() if rows), default=0.0), sure


def _gaps(new, old):
    if new.keys() != old.keys():
        raise AuditError("两版代码在同一批里答的题不一样，不能比较。同一批必须出同样的题")
    return [round(new[item] - old[item], 9) for item in old]
