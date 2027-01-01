"""把检查的结果写给人看。终端文字、PR 评论、网页和 JSON，说的是同一份回答。"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from html import escape

from research_loop.judge import BETTER, BROKEN, RATE, UNSURE, WORSE, Found, Stop
from research_loop.store import money

LIMIT = 60_000  # GitHub 的评论最长 65536 个字符
SHOWN = 400  # 网页里一个提交最多放几行改动
HOME = "https://github.com/hydrogenccc/research-loop"
COLORS = {BETTER: "ok", WORSE: "bad", UNSURE: "wait", BROKEN: "bad"}


@dataclass(frozen=True)
class Version:
    """一版代码。第 0 版是改动之前的，往后每个提交一版。"""

    commit: str
    title: str
    versus: int | None  # 和第几版比，一般就是前一版
    found: Found
    right: float | None  # 正确率，跑不起来是 None
    price: float  # 每千道题花多少钱，没写单价是 0
    dearer: float | None  # 每题的费用是所比那一版的几倍
    lines: int  # 比前一版多写几行
    diff: str
    slips: str  # 有几道题出错


@dataclass(frozen=True)
class Report:
    goal: str
    metric: str
    versions: tuple[Version, ...]
    last: int  # 最后一个能跑的是第几版
    whole: Found  # 它和改动之前的比
    stop: Stop
    margin: float
    attempt: int  # 这些题是第几次拿来考
    questions: int  # 一共用了多少道题
    fewer: int  # 停在推荐的那一版，比最后一版少几行代码
    dearer: float | None  # 推荐的那一版，每题的费用是最后一版的几倍
    spent: float
    notes: tuple[str, ...]  # 要提醒用户的话
    require: str = ""
    passed: bool | None = None  # 达没达到用户的要求，没有要求是 None
    history: str = ""  # 这些题考过几次，藏在 PR 评论里给下一个 PR 看，见 store.py


def points(value):
    """0.084 写成 +8.4，单位是百分点。不到 0.05 的多写一位，免得看着像 0。"""
    text = f"{100 * value:+.{1 if abs(100 * value) >= .05 else 2}f}".replace("-", "−")
    return "0.0" if text[1:] == "0.00" else text


def _found(found):
    return f"{points(found.diff)}（{points(found.low)} 至 {points(found.high)}）"


def _enough(found):
    """“看不出”时，照这次的差距，大约要多少道题才分得清。差得太远就不说了。范围的宽度和题数的平方根成反比。"""
    if found.verdict != UNSURE or not found.diff or found.error:
        return ""
    count = found.items * ((found.high - found.low) / 2 / (.77 * abs(found.diff))) ** 2  # 乘 0.77，是要有八成的把握
    return f"照这个差距，大约要 {float(f'{count:.1g}'):.0f} 道题才分得清" if found.items < count < 20 * found.items else ""


def headline(report):
    """一句话的结论。"""
    if not report.last:
        return "没法比：没有一个提交跑得起来"
    said = {BETTER: "整体真的变好了", WORSE: "整体变差了", UNSURE: "看不出整体有没有变好", BROKEN: "没法比"}[report.whole.verdict]
    if report.stop.at < report.last:
        if not report.stop.at:
            return said + "，不建议合并"
        said += f"，{'' if report.whole.verdict == BETTER else '一定要用的话，'}停在第 {report.stop.at} 个提交就够了"
    return said


def answers(report):
    """几个问题的回答：[(问题, 一句话的答案, 细节)]。只有一个提交时，前两个问题是同一个。"""
    return [_whole(report), *([_each(report)] if len(report.versions) > 2 else []), _stop(report)]


def _whole(report):
    found, first, last = report.whole, report.versions[0], report.versions[report.last]
    if not report.last:
        return "整体真的变好了吗", "没法比", f"没有一个提交跑得起来。{found.error}"
    said = {BETTER: "真的变好了", WORSE: "变差了", UNSURE: "看不出", BROKEN: "没法比"}[found.verdict]
    if found.verdict == BROKEN:
        return "整体真的变好了吗", said, found.error
    text = f"{report.metric}从 {first.right:.1%} 到 {last.right:.1%}，{_found(found)}"
    if first.right == last.right == 0:
        text += "。改前改后都一道没答对，多半是答案的写法和标准答案对不上"
    if first.right == 1:
        text += "。改动之前就全答对了，题太容易，看不出还能不能更好，要换难一点的"
    if more := _enough(found):
        text += f"。{more}"
    if broken := len(report.versions) - 1 - report.last:
        text += f"。最后 {broken} 个提交跑不起来，这里比的是第 {report.last} 个"
    return "整体真的变好了吗", said, text


def _each(report):
    words = [version.found.verdict for version in report.versions[1:]]
    others = "，".join(f"{words.count(word)} 个{word}" for word in (WORSE, UNSURE, BROKEN) if word in words)
    return "哪几处真有用", f"{len(words)} 个提交里 {words.count(BETTER)} 个真有用", others


def _stop(report):
    end, question = report.stop, "停在哪一版就够了"
    behind = report.last - end.at
    if not behind:
        if not end.at:
            return question, "改动之前的那一版", "后面没有一版跑得起来"
        why = f"再往前一版，可能差到 {100 * end.risk:.1f} 个百分点" + ("" if end.sure else "。题再多些，也许能停得更早")
        return question, f"第 {end.at} 个提交" + ("，也就是最后一版" if end.at == len(report.versions) - 1 else ""), why
    near = f"后面 {behind} 个提交" if end.at else "这些提交" if behind > 1 else "这个提交"
    text = (f"能证明{near}没有更好" if end.most < .0005 else
            f"能证明{near}最多再好 {100 * end.most:.1f} 个百分点，实际答下来{f'高 {100 * end.gap:.1f}' if end.gap >= .0005 else '没有更高'}")
    if report.fewer > 0:
        text += f"。停在这里少 {report.fewer} 行代码"
    if report.dearer and report.dearer > 1.1:
        text += f"。不过它每题的费用是最后一版的 {report.dearer:.1f} 倍，在意花费就用最后一版"
    return question, f"第 {end.at} 个提交" if end.at else "改动之前的那一版，不建议合并", text


def take(report):
    """取出推荐那一版的命令。不用改、或者就是最后一版时没有。"""
    return f"git switch -c picked {report.versions[report.stop.at].commit}" if 0 < report.stop.at < len(report.versions) - 1 else ""


def _told(report, number):
    """一个提交的结果：(判断, 数字, 补充说明)。"""
    version, found, more = report.versions[number], report.versions[number].found, []
    if found.verdict == BROKEN:
        return BROKEN, "", [found.error]
    if version.versus != number - 1:
        more.append(f"前一个提交跑不起来，所以和{f'第 {version.versus} 个提交' if version.versus else '改动之前的'}比")
    if not found.changed:
        more.append("每道题答的都一样")
    if version.dearer and abs(version.dearer - 1) >= .05:
        more.append(f"每题费用是前一版的 {version.dearer:.2g} 倍" + (f"，每千题 {money(version.price)}" if version.price else ""))
    return found.verdict, _found(found), [*more, *filter(None, (version.slips, found.error))]


def footnotes(report):
    sure = (f"以上判断和范围同时都对的把握是 {100 * (1 - RATE):g}%。" if report.attempt == 1 else
            f"这些题已经考过 {report.attempt - 1} 次，所以这次的标准更严。不管再考多少次，所有判断同时都对的把握都不低于 {100 * (1 - 2 * RATE):g}%。")
    early = any(version.found.verdict in (BETTER, WORSE) and version.found.items < report.questions for version in report.versions[1:])
    unsure = any(found.verdict == UNSURE for found in (report.whole, *(version.found for version in report.versions[1:])))
    return [sure] + ["看不出：分不清是变好还是碰巧，不等于没用。题越多，分得越清。"] * unsure + ["有的提交范围比较宽：已经有了结论，就没有再答下去，省时间和钱。"] * early


def _intro(report):
    return f"改前改后的每一版，都换了没见过的题重考，一共用了 {report.questions} 道。下面的加减都是百分点，括号里是可信范围。"


def _required(report):
    want = {"better": "证明整体真的变好", "no-worse": f"证明整体最多差 {100 * report.margin:g} 个百分点"}.get(report.require)
    return f"合并的要求是{want}：{'达到了' if report.passed else '没有达到'}" if want else ""


def as_text(report):
    """终端里的文字。"""
    lines = [f"{report.goal}：{headline(report)}", _intro(report), ""]
    for question, answer, detail in answers(report):
        lines.append(f"{question}：{answer}" + (f"。{detail}" if detail else ""))
        if question == "哪几处真有用":
            lines += _list(report)
        if question == "停在哪一版就够了" and take(report):
            lines.append(f"  取出这一版：{take(report)}")
    if len(report.versions) == 2:
        lines[3:3] = [*_list(report), ""]
    return "\n".join([*lines, "", *filter(None, [_required(report), *footnotes(report), f"花了 {money(report.spent)}" if report.spent else ""])])


def _list(report):
    lines = []
    for number, version in enumerate(report.versions[1:], 1):
        verdict, numbers, more = _told(report, number)
        lines.append(f"  {number}. {version.commit[:7]} {verdict}{' ' + numbers if numbers else ''}  {version.title}")
        lines += [f"     {line}" for line in more]
    return lines


def as_json(report):
    return json.dumps(asdict(report) | {"answers": [dict(zip(("question", "answer", "detail"), one)) for one in answers(report)], "take": take(report)},
                      ensure_ascii=False, indent=1)


# ---------- PR 评论 ----------

def as_markdown(report):
    rows = ["| | 提交 | 换新题重考的结果 |", "|---|---|---|"]
    for number, version in enumerate(report.versions[1:], 1):
        verdict, numbers, more = _told(report, number)
        told = [f"**{verdict}**" if verdict == BETTER else verdict, *filter(None, [numbers]), *map(_plain, more)]
        rows.append(f"| {number} | `{version.commit[:7]}` {_plain(version.title)} | {'<br>'.join(told)} |")
    said = answers(report)
    parts = [f"### {headline(report)}", f"{_plain(report.goal)}。{_intro(report)}",
             "\n".join(f"- **{question}**：{answer}" + (f"。{_plain(detail)}" if detail else "") for question, answer, detail in said), "\n".join(rows)]
    if required := _required(report):
        parts.insert(1, f"**{required}**")
    if report.notes:
        parts.append("\n".join(f"- 注意：{_plain(note)}" for note in report.notes))
    end = [*([_fold("取出推荐的那一版", take(report))] if take(report) else []),
           f"<sub>由 [Research Loop]({HOME}) 生成。{''.join(footnotes(report))}</sub>", *filter(None, [report.history])]
    while len("\n\n".join([*parts, *end])) > LIMIT:  # 提交太多，放不下的从后面省掉
        rows = rows[:-1 - len(rows) // 4]
        parts[parts.index(next(part for part in parts if part.startswith("| | 提交")))] = "\n".join([*rows, "| | | 后面的放不下了，在本机运行同一条命令可以看全 |"])
    return "\n\n".join([*parts, *end]) + "\n"


def _plain(text):
    """提交标题是别人写的：不让它改变排版、插入网页代码，也不让它 @ 到人。"""
    return escape(re.sub(r"([\\`*_\[\]|~#])", r"\\\1", " ".join(text.split())), quote=False).replace("@", "@\u200b")


def _fold(title, text):
    fence = "~" * max(6, 1 + max(map(len, re.findall("~+", text)), default=0))  # 比里面最长的一串还长，里面的内容才关不掉它
    return f"<details><summary>{title}</summary>\n\n{fence}\n{text.rstrip()}\n{fence}\n\n</details>"


# ---------- 网页 ----------

STYLE = """
:root{color-scheme:light dark;--bg:#f5f7f9;--card:#fff;--ink:#17212b;--muted:#5a6570;--line:#d4dae0;--ok:#11704a;--bad:#c2371b;--wait:#7b8794}
@media(prefers-color-scheme:dark){:root{--bg:#12171c;--card:#1a2127;--ink:#e8edf1;--muted:#9aa6b1;--line:#333e48;--ok:#5ec99a;--bad:#ff8f73;--wait:#8895a2}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.7 -apple-system,"PingFang SC","Microsoft YaHei","Noto Sans CJK SC",sans-serif}
main{max-width:880px;margin:0 auto;padding:clamp(24px,5vw,52px) 18px 60px}h1{font-size:clamp(23px,4.6vw,32px);line-height:1.35;margin:0 0 8px}h1 span{display:inline-block}
h2{font-size:19px;margin:38px 0 10px}p{margin:0 0 10px}.muted{color:var(--muted)}.small{font-size:14px}.ok{color:var(--ok)}.bad{color:var(--bad)}.wait{color:var(--muted)}
.sums{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:12px;margin:22px 0}.sums>div,.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:15px 18px}
.sums strong{display:block;font-size:20px;line-height:1.4;margin:2px 0 4px}.sums p{margin:0;font-size:14px;color:var(--muted);font-variant-numeric:tabular-nums}
.scroll{overflow-x:auto}.chart{position:relative;height:230px;min-width:calc(var(--n)*38px);margin:34px 0 30px}.chart svg{position:absolute;inset:0;width:100%;height:100%;overflow:visible}
.chart polyline{fill:none;stroke:var(--wait);stroke-width:2;vector-effect:non-scaling-stroke}.chart i,.chart b,.chart span,.chart u,.chart em{position:absolute;transform:translate(-50%,-50%)}
.chart i{width:13px;height:13px;border-radius:50%;background:currentColor;border:2px solid var(--card)}.chart b{margin-top:-20px;padding:0 3px;line-height:1.3;background:var(--card);font-size:13px;font-variant-numeric:tabular-nums}
.chart span{top:calc(100% + 16px);font-size:13px;color:var(--muted);white-space:nowrap}.chart u{top:50%;height:100%;border-left:1px dashed var(--ink);opacity:.5}.chart em{top:-20px;font-size:13px;font-style:normal;white-space:nowrap}
details{border-top:1px solid var(--line)}details:first-child{border:0}summary{list-style:none;cursor:pointer;padding:10px 0;display:grid;grid-template-columns:22px minmax(0,1fr) 200px 56px;gap:2px 14px;align-items:center}
summary::-webkit-details-marker{display:none}summary .n{color:var(--muted)}summary .tag{text-align:right;font-size:14px;font-weight:600;line-height:1.35}summary small{display:block;font-weight:400;font-size:13px;font-variant-numeric:tabular-nums}
.strip{position:relative;height:24px;display:block}.strip::before{content:"";position:absolute;left:0;right:0;top:50%;border-top:1px solid var(--line)}.strip u{position:absolute;top:1px;bottom:1px;left:50%;border-left:1px dashed var(--muted)}
.strip s{position:absolute;top:50%;height:8px;margin-top:-4px;border-radius:4px;background:currentColor;opacity:.42}.strip b{position:absolute;top:50%;width:10px;height:10px;margin:-5px 0 0 -5px;border-radius:50%;background:var(--ink)}
.more{padding:0 0 12px 36px}code,pre{font:13px/1.6 ui-monospace,Menlo,Consolas,monospace}pre{background:var(--bg);border:1px solid var(--line);border-radius:8px;padding:11px 13px;margin:8px 0;max-height:420px;overflow:auto}ul{padding-left:1.2em;margin:0}
:focus-visible{outline:2px solid var(--ink);outline-offset:2px}@media(max-width:680px){summary{grid-template-columns:18px minmax(0,1fr) auto;gap:2px 8px}summary .strip{grid-column:2/-1;grid-row:2}.more{padding-left:26px}}
"""


def as_html(report):
    """一个网页文件，不用联网，也没有脚本。"""
    said = answers(report)
    color = COLORS[report.whole.verdict]
    title = "，".join(f"<span>{escape(part)}</span>" for part in headline(report).split("，"))  # 手机上从逗号处换行
    cards = "".join(f"<div><span class='small muted'>{escape(question)}</span><strong{f' class={color}' if i == 0 else ''}>{escape(answer)}</strong><p>{escape(detail)}</p></div>"
                    for i, (question, answer, detail) in enumerate(said))
    reach = max([.01] + [abs(end) for version in report.versions[1:] if version.found.items for end in (version.found.low, version.found.high)])
    rows = "".join(_row(report, number, reach) for number in range(1, len(report.versions)))
    parts = [f"<p class=muted>{escape(report.goal)}</p><h1 class={color}>{title}</h1><p class='muted'>{escape(_intro(report))}</p>", f"<div class=sums>{cards}</div>"]
    if required := _required(report):
        parts.append(f"<p class={'ok' if report.passed else 'bad'}><b>{escape(required)}</b></p>")
    if command := take(report):
        parts.append(f"<p class=small>取出推荐的那一版，放到新分支 picked 上：</p><pre>{escape(command)}</pre>")
    parts += [f"<h2>每一版的{escape(report.metric)}</h2><div class='card scroll'>{_chart(report)}</div>",
              f"<h2>逐个提交看</h2><div class=card>{rows}</div><p class='small muted' style='margin-top:10px'>虚线是没有变化，圆点是实际差多少，色条是可信范围。点开看改了什么。</p>"]
    if report.notes:
        parts.append("<h2>要留意的</h2><ul class=small>" + "".join(f"<li>{escape(note)}</li>" for note in report.notes) + "</ul>")
    spent = [f"这次检查花了 {money(report.spent)}。"] if report.spent else []
    parts.append("<h2>怎么看这份报告</h2><p class='small muted'>" + "<br>".join(map(escape, [*footnotes(report), *spent])) + f"<br>由 <a href='{HOME}'>Research Loop</a> 生成。</p>")
    return (f"<!doctype html><html lang=zh-CN><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'><title>{escape(report.goal)}</title>"
            f"<style>{STYLE}</style><main>{''.join(parts)}</main></html>\n")


def _chart(report):
    """每一版的正确率连成一条线。位置都写成百分比，所以手机上也看得清。"""
    shown, count = [(i, version) for i, version in enumerate(report.versions) if version.right is not None], len(report.versions)
    low, high = min(version.right for _, version in shown), max(version.right for _, version in shown)
    edge = max(.02, (high - low) * .15)
    at = {i: (100 * (i + .5) / count, 100 * (high + edge - version.right) / (high - low + 2 * edge)) for i, version in shown}
    line = " ".join(f"{x:.2f},{y:.2f}" for x, y in at.values())
    named = {0, report.stop.at, report.last} | {i for i, version in shown if count <= 14 or version.found.verdict == BETTER}
    dots = "".join(f"<i class={COLORS.get(version.found.verdict, 'wait')} style='left:{at[i][0]:.2f}%;top:{at[i][1]:.2f}%'></i>"
                   + (f"<b style='left:{at[i][0]:.2f}%;top:{at[i][1]:.2f}%'>{100 * version.right:.1f}</b>" if i in named else "") for i, version in shown)
    names = "".join(f"<span style='left:{100 * (i + .5) / count:.2f}%'>{i or '改动前'}</span>" for i in range(count))
    x = at[report.stop.at][0]
    return (f"<div class=chart style='--n:{count}'><svg viewBox='0 0 100 100' preserveAspectRatio=none aria-hidden=true><polyline points='{line}'/></svg>"
            f"<u style='left:{x:.2f}%'></u><em style='left:{x:.2f}%'>停在这里就够了</em>{dots}{names}</div>")


def _row(report, number, reach):
    version, found = report.versions[number], report.versions[number].found
    verdict, numbers, more = _told(report, number)

    def place(value):
        return f"{50 + 50 * max(-1, min(1, value / reach)):.1f}"
    strip = (f"<u></u><s class={COLORS[verdict]} style='left:{place(found.low)}%;right:{100 - float(place(found.high)):.1f}%'></s><b style='left:{place(found.diff)}%'></b>"
             if numbers else "")
    counted = f"{found.items} 道题里 {found.changed} 道的得分变了" if numbers else ""
    lines = version.diff.splitlines()
    rest = f"<p class=small>后面还有 {len(lines) - SHOWN} 行，用 git show {version.commit} 看全部。</p>" if len(lines) > SHOWN else ""
    patch = "\n".join(f"<span class={'ok' if line[0] == '+' else 'bad'}>{escape(line)}</span>" if line[:1] in ("+", "-") else escape(line) for line in lines[:SHOWN])
    about = "。".join(filter(None, [f"和前一版比：{numbers}" if numbers else "", counted, _enough(found), *more, f"多写 {version.lines} 行" if version.lines else ""]))
    return (f"<details><summary><span class=n>{number}</span><span>{escape(version.title)} <code class=muted>{version.commit[:7]}</code></span>"
            f"<span class=strip>{strip}</span><span class='tag {COLORS[verdict]}'>{verdict}{f'<small>{points(found.diff)}</small>' if numbers else ''}</span></summary>"
            f"<div class=more><p class=small>{escape(about)}</p><pre>{patch}</pre>{rest}</div></details>")
