"""研究流程的命令：run、explore、audit、resume、studies、report、diff、decide。"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from research_loop import plan as planning
from research_loop.commits import describe, read_commits
from research_loop.explore import explore
from research_loop.gate import key_for, money, services
from research_loop.study import StudyError, deepseek_write, load_plan, run, schedule
from research_loop.summary import as_markdown
from research_loop.table import about
from research_loop.view import any_decide, any_overview, command, list_studies, take

COMMANDS = ("run", "explore", "audit", "resume", "studies", "report", "diff", "decide")


def add_commands(commands):
    start = commands.add_parser("run", help="按计划跑实验，直到得出结论或跑满种子")
    start.add_argument("plan", type=Path)
    search = commands.add_parser("explore", help="让模型反复改代码找改进，只汇报经得起复验的")
    search.add_argument("plan", type=Path)
    checkup = commands.add_parser("audit", help="把 Git 里已有的提交逐个复验，标出哪些真的有用")
    checkup.add_argument("plan", type=Path)
    checkup.add_argument("span", metavar="起点..终点", help="例如 main..HEAD。起点是改动之前的那个提交")
    checkup.add_argument("--untangle", action="store_true",
                         help="没用的提交和别的缠在一起、程序拆不开时，让模型来拆。会把代码发给 DeepSeek 或计划里写的 agent")
    checkup.add_argument("--patch", type=Path, metavar="文件", help="有精简版时，把它写成补丁文件")
    checkup.add_argument("--summary", type=Path, metavar="文件", help="把结果写成 Markdown 表格，适合贴到 PR 里")
    for parser in (search, checkup):
        parser.add_argument("--no-isolation", action="store_true",
                            help="不隔离，直接运行模型写的代码。它能读写你的文件，只在一次性的机器上使用")
    again = commands.add_parser("resume", help="接着跑中断的研究，已有的运行不重跑")
    again.add_argument("study")
    for parser in (start, again):
        parser.add_argument("--model", choices=["deepseek"], help="由模型写结论；不填就用固定句式")
    again.add_argument("--budget", type=float, help="换掉计划里的花费上限，和 prices 用同一种货币")
    commands.add_parser("studies", help="列出所有研究")
    commands.add_parser("report", help="查看一项研究").add_argument("study")
    patch = commands.add_parser("diff", help="输出探索留下的改动，可以交给 git apply")
    patch.add_argument("study")
    patch.add_argument("--proven", action="store_true", help="只要证实有用的改动")
    choose = commands.add_parser("decide", help="由人决定是否采用结论")
    choose.add_argument("study")
    choose.add_argument("--who", required=True)
    choose.add_argument("--reason", required=True)
    side = choose.add_mutually_exclusive_group(required=True)
    side.add_argument("--accept", action="store_true")
    side.add_argument("--reject", action="store_true")


def explore_lines(view):
    plan, end = view["plan"], view["conclusion"]
    lines = [plan["goal"], f"状态：{view['status']}",
             f"{view['runs']} 次运行，{view['failed']} 次失败，用时 {view['run_seconds']} 秒"
             + (f"；调用{'智能体' if plan.get('agent') else '模型'} {view['model_calls']} 次" if view["model_calls"] else "")
             + (f"，{view['tokens']} 个 token" if view["tokens"] else "")
             + (f"；按计划里的单价，答题花了 {money(view['paid'])}" if view["paid"] else "")]
    for item, found in zip(view["ideas"], _all_found(view), strict=True):
        gap = item.get("screen")
        change = "" if gap is None else "，初看没有变化" if gap == 0 else f"，初看{'改善' if gap > 0 else '变差'} {abs(gap):.4g}"
        name = f"{item['commit']} " if item["commit"] else ""
        lines.append(f"{item['index'] + 1}. {name}{item['idea']}\n   "
                     + (found or "还没有复验" if view["audit"] else f"{item['outcome']}{change}{'，' + found if found else ''}"))
    if end:
        lines += ["", end["text"]]
        if view["audit"] and view["stuck"] and not view["model_calls"]:
            lines.append("重新运行时加 --untangle，可以让模型来拆，会把代码发给它。")
        if view["audit"] and view["take"]["lean"]:
            lines += ["", "取出精简版，放到新分支 lean 上：", *("  " + line for line in view["take"]["lean"])]
        elif view["take"]["all"]:
            lines += ["", "取出改动：", *("  " + line for line in view["take"]["all"])]
            if view["lean"]:
                lines.append("只要精简版，就给 diff 加 --proven")
            elif view["unproven_tail"]:
                lines.append(f"末尾 {view['unproven_tail']} 个改动没有单独证实。不想带上它们，就给 diff 加 --proven；这个版本没有单独上过测试集")
    if view["decision"]:
        d = view["decision"]
        lines += ["", f"{d['who']}决定{d['decision']}：{d['reason']}"]
    return lines


def _all_found(view):
    """每个改动的复验结果，还没有复验的是 None。"""
    before, found = view["cost"], []
    for item in view["ideas"]:
        found.append(_found(item, before) if item["proof"] else None)
        before = item.get("cost") or before
    return found


def _found(item, before):
    """复验的结果：说法、差距、区间，以及费用变成上一版的几倍。"""
    proof = item["proof"]
    said = proof["verdict"] or ("单独得到证实" if proof["proven"] else "没有单独证实")
    if not proof["looks"]:
        return f"{said}：{item.get('why', '')}"
    look = proof["looks"][-1]
    if "items" not in look:
        count = f"{look['seeds']} 个种子"
    elif look.get("changed"):
        count = f"{look['items']} 道题里 {look['changed']} 道的得分变了"
    else:
        count = f"{look['items']} 道题" + ("的得分全都没变" if "changed" in look else "")
    text = f"{said}：{look['diff']:+.3f}（{look['low']:+.3f} 至 {look['high']:+.3f}），{count}"
    if times := cost_change(item["cost"], before):
        text += f"，费用是上一版的 {times:.2g} 倍"
    if slips := item.get("slips"):
        text += f"。有 {slips['count']} 道题出错，算没答对：{slips['why']}"
    return text


def cost_change(cost, before):
    """费用是原来的几倍，差不到 5% 就不提。没写单价时按 token 数算。"""
    if not cost or not before:
        return None
    new, old = (c.get("price") or c["input"] + c["output"] for c in (cost, before))
    return new / old if old and abs(new / old - 1) >= .05 else None


def as_lines(view):
    if view.get("kind") == "explore":
        return explore_lines(view)
    plan, end = view["plan"], view["conclusion"]
    lines = [plan["question"], f"状态：{view['status']}",
             f"{plan['claim']}，{plan['metric']} {'越低越好' if plan['lower_is_better'] else '越高越好'}",
             f"共 {len(view['runs'])} 次运行，{view['failed']} 次失败，用时 {view['run_seconds']} 秒"]
    for i, look in enumerate(view["looks"], 1):
        gap = "" if look["diff"] is None else (
            f"，优势 {look['diff']:+.4g}，{look['level']:g}% 区间 {look['low']:+.4g} 至 {look['high']:+.4g}")
        lines.append(f"第 {i}/{len(view['look_at'])} 次查看，{look['seeds']} 个种子：{look['verdict']}{gap}")
    if end:
        lines += ["", end["text"]]
    if view["drafts"]:
        wrong = [p for d in view["drafts"] for p in d["problems"]]
        lines.append(f"（模型写了 {len(view['drafts'])} 稿" + (
            f"，核对时发现：{'；'.join(wrong)}" if wrong else "，核对通过") + "）")
    if view["decision"]:
        d = view["decision"]
        lines += ["", f"{d['who']}决定{d['decision']}：{d['reason']}"]
    return lines


def _full_id(journal, start):
    """编号写开头几位就行，但不能同时对上好几个。"""
    found = [item["id"] for item in journal.list_campaigns() if item["id"].startswith(start)]
    if len(found) != 1:
        raise StudyError(f"有 {len(found)} 项研究以 {start} 开头，请多写几位" if found else f"没有找到研究 {start}")
    return found[0]


def handle(args, journal):
    """返回退出码；不是研究命令时返回 None。"""
    if args.command not in COMMANDS:
        return None

    def tell(text):
        print(text, flush=True)
    try:
        if hasattr(args, "study"):
            args.study = _full_id(journal, args.study)
        past = any_overview(journal, args.study) if args.command == "resume" else {}
        if args.command in ("explore", "audit") or past.get("kind") == "explore":
            plan, files = (past["plan"], None) if past else planning.load_plan(args.plan, getattr(args, "span", None))
            agent, checking = plan.get("agent"), args.command == "audit" or past.get("audit")
            asks = not checking or getattr(args, "untangle", False)
            if asks and not agent and not Path(os.environ.get("RESEARCH_MODEL_ENV", "")).is_file():
                raise StudyError("请把 RESEARCH_MODEL_ENV 指向填好的 .env 文件，或在计划里写 agent")
            if plan.get("model"):
                try:
                    paid = [key_for(service) for service in services(plan["model"]).values()]
                except OSError as error:
                    raise StudyError(str(error)) from error
            if not past and plan["questions"]:
                for line in about(plan):
                    tell(line)
            if not past and plan["model"] and "budget" not in plan["model"] and any(paid):
                tell("注意：计划里没有写 budget，问模型的花费没有上限。")
            who = f"你指定的智能体（{' '.join(agent)[:60]}…）" if agent else " DeepSeek"
            if args.command == "audit":
                files, commits = read_commits(plan, args.span)
                for line in describe(plan, args.span, files, commits):
                    tell(line)
                if args.untangle:
                    tell(f"遇到拆不开的提交，会把它们改过的文件发给{who}。")
                study = explore(journal, plan, files, isolated=not args.no_isolation, tell=tell, commits=commits,
                                          untangle=args.untangle)
            elif args.command == "explore":
                tell(f"会把 {'、'.join(files)} 的代码和运行报错发给{who}，"
                     f"最多试 {plan['ideas']} 个想法。你的文件不会被改动。")
                study = explore(journal, plan, files, isolated=not args.no_isolation, tell=tell)
            else:
                study = explore(journal, study_id=args.study, tell=tell, budget=args.budget)
            view = any_overview(journal, study)
            if getattr(args, "patch", None) and view["take"]["lean"]:
                args.patch.write_text(view["lean"]["diff"], encoding="utf-8")
                view["take"] = take(journal, view, args.patch)
            lines = as_lines(view)
            if getattr(args, "summary", None):  # 看摘要的人拿不到这台机器上的路径，只留补丁的文件名
                there = [line.replace(str(args.patch), args.patch.name) if args.patch else line for line in lines]
                args.summary.write_text(as_markdown(view, _all_found(view), there), encoding="utf-8")
            print("\n" + "\n".join(lines))
            print(f"\n研究编号 {study}")
        elif args.command in ("run", "resume"):
            writer = None
            if args.model:
                if not Path(os.environ.get("RESEARCH_MODEL_ENV", "")).is_file():
                    raise StudyError("请把 RESEARCH_MODEL_ENV 指向填好的 .env 文件")
                writer = deepseek_write
            if args.command == "run":
                plan = load_plan(args.plan)
                print(f"将在每个方法 {'、'.join(map(str, schedule(plan)))} 个种子时查看结果", flush=True)
                study = run(journal, plan, write_with=writer, tell=tell)
            else:
                study = run(journal, study_id=args.study, write_with=writer, tell=tell)
            print("\n" + "\n".join(as_lines(any_overview(journal, study))))
            print(f"\n研究编号 {study}")
        elif args.command == "studies":
            for item, view in list_studies(journal):
                print(f"{item['id']}  {view['status']}  {item['title']}")
        elif args.command == "report":
            print("\n".join(as_lines(any_overview(journal, args.study))))
        elif args.command == "diff":
            view = any_overview(journal, args.study)
            if not view.get("diff"):
                raise StudyError("这项研究没有留下改动")
            if not (view["conclusion"] or {}).get("held"):
                print("注意：这些改动没有通过全部检验，不建议采用", file=sys.stderr)
            if args.proven and view["lean"]:
                print(f"这是精简版，已去掉第 {view['lean']['gone_text']} 个{'提交' if view['audit'] else '改动'}。在 git apply 之前先回到改动前的版本", file=sys.stderr)
            elif args.proven and view["proven_diff"]:
                print(f"已去掉末尾 {view['unproven_tail']} 个没有单独证实的改动。这个版本没有单独上过测试集", file=sys.stderr)
            print(args.proven and view["proven_diff"] or view["diff"], end="")
        else:
            if not sys.stdin.isatty():
                raise StudyError("采用结论需要人在终端里确认，不能由程序代输")
            end = any_overview(journal, args.study)["conclusion"]
            print(end["text"] if end else "还没有结论")
            word = "采用" if args.accept else "不采用"
            if input(f"确认请输入“{word}”：").strip() != word:
                raise StudyError("没有确认，未记录")
            any_decide(journal, args.study, args.who, args.accept, args.reason)
            print("已记录")
    except StudyError as error:
        print(f"无法继续：{error}", file=sys.stderr)
        return 2
    except OSError as error:  # 断网、模型服务出错等，已有的记录都在
        print(f"中断了：{error}。用 {command(journal)} studies 查编号，再用 resume 接着跑", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print(f"\n已中断。用 {command(journal)} studies 查编号，再用 resume 接着跑", file=sys.stderr)
        return 130
    return 0
