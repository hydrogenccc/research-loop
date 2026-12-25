"""研究流程的命令：run、explore、resume、studies、report、diff、decide。"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from research_loop import explore as exploring
from research_loop.explore import any_decide, any_overview, list_studies
from research_loop.study import StudyError, deepseek_write, load_plan, run, schedule

COMMANDS = ("run", "explore", "resume", "studies", "report", "diff", "decide")


def add_commands(commands):
    start = commands.add_parser("run", help="按计划跑实验，直到得出结论或跑满种子")
    start.add_argument("plan", type=Path)
    search = commands.add_parser("explore", help="让模型反复改代码找改进，只汇报经得起复验的")
    search.add_argument("plan", type=Path)
    search.add_argument("--no-isolation", action="store_true",
                        help="不隔离，直接运行模型写的代码。它能读写你的文件，只在一次性的机器上使用")
    again = commands.add_parser("resume", help="接着跑中断的研究，已有的运行不重跑")
    again.add_argument("study")
    for parser in (start, again):
        parser.add_argument("--model", choices=["deepseek"], help="由模型写结论；不填就用固定句式")
    commands.add_parser("studies", help="列出所有研究")
    commands.add_parser("report", help="查看一项研究").add_argument("study")
    patch = commands.add_parser("diff", help="输出探索留下的改动，可以交给 git apply")
    patch.add_argument("study")
    patch.add_argument("--proven", action="store_true", help="去掉末尾没有单独证实的改动")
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
             f"{view['runs']} 次运行，{view['failed']} 次失败，用时 {view['run_seconds']} 秒；"
             f"调用{'智能体' if plan.get('agent') else '模型'} {view['model_calls']} 次"
             + (f"，{view['tokens']} 个 token" if view["tokens"] else "")]
    for item in view["ideas"]:
        gap = item.get("screen")
        change = "" if gap is None else "，初看没有变化" if gap == 0 else f"，初看{'改善' if gap > 0 else '变差'} {abs(gap):.4g}"
        proof = "" if not item["proof"] else "，单独得到证实" if item["proof"]["proven"] else "，没有单独证实"
        lines.append(f"{item['index'] + 1}. {item['idea']}\n   {item['outcome']}{change}{proof}")
    if end:
        lines += ["", end["text"]]
        if end.get("held"):
            lines.append(f"取出改动：cd {plan['folder']}，再用 research-loop diff {view['study']} 的输出执行 git apply")
            if view["unproven_tail"]:
                lines.append(f"末尾 {view['unproven_tail']} 个改动没有单独证实。不想带上它们，就给 diff 加 --proven；这个版本没有单独上过测试集")
    if view["decision"]:
        d = view["decision"]
        lines += ["", f"{d['who']}决定{d['decision']}：{d['reason']}"]
    return lines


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
        if args.command == "explore" or (
                args.command == "resume" and any_overview(journal, args.study).get("kind") == "explore"):
            plan, files = (exploring.load_plan(args.plan) if args.command == "explore"
                           else (any_overview(journal, args.study)["plan"], None))
            agent = plan.get("agent")
            if not agent and not Path(os.environ.get("RESEARCH_MODEL_ENV", "")).is_file():
                raise StudyError("请把 RESEARCH_MODEL_ENV 指向填好的 .env 文件，或在计划里写 agent")
            if args.command == "explore":
                who = f"你指定的智能体（{' '.join(agent)[:60]}…）" if agent else "DeepSeek"
                tell(f"会把 {'、'.join(files)} 的代码和运行报错发给{who}，"
                     f"最多试 {plan['ideas']} 个想法。你的文件不会被改动。")
                study = exploring.explore(journal, plan, files, isolated=not args.no_isolation, tell=tell)
            else:
                study = exploring.explore(journal, study_id=args.study, tell=tell)
            print("\n" + "\n".join(as_lines(any_overview(journal, study))))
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
            if args.proven and view["proven_diff"]:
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
        print(f"中断了：{error}。用 research-loop studies 查编号，再用 resume 接着跑", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\n已中断。用 research-loop studies 查编号，再用 resume 接着跑", file=sys.stderr)
        return 130
    return 0
