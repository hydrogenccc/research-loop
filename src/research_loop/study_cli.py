"""研究流程的命令：run、resume、studies、report、decide。"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from research_loop.study import (StudyError, decide, deepseek_write, latest, load_plan, overview, run,
                                 schedule)


def add_commands(commands):
    start = commands.add_parser("run", help="按计划跑实验，直到得出结论或跑满种子")
    start.add_argument("plan", type=Path)
    again = commands.add_parser("resume", help="接着跑中断的研究，已有的运行不重跑")
    again.add_argument("study")
    for parser in (start, again):
        parser.add_argument("--model", choices=["deepseek"], help="由模型写结论；不填就用固定句式")
    commands.add_parser("studies", help="列出所有研究")
    commands.add_parser("report", help="查看一项研究").add_argument("study")
    choose = commands.add_parser("decide", help="由人决定是否采用结论")
    choose.add_argument("study")
    choose.add_argument("--who", required=True)
    choose.add_argument("--reason", required=True)
    side = choose.add_mutually_exclusive_group(required=True)
    side.add_argument("--accept", action="store_true")
    side.add_argument("--reject", action="store_true")


def as_lines(view):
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


def handle(args, journal):
    """返回退出码；不是研究命令时返回 None。"""
    if args.command not in ("run", "resume", "studies", "report", "decide"):
        return None
    try:
        if args.command in ("run", "resume"):
            writer = None
            if args.model:
                if not Path(os.environ.get("RESEARCH_MODEL_ENV", "")).is_file():
                    raise StudyError("请把 RESEARCH_MODEL_ENV 指向填好的 .env 文件")
                writer = deepseek_write
            if args.command == "run":
                plan = load_plan(args.plan)
                print(f"将在每个方法 {'、'.join(map(str, schedule(plan)))} 个种子时查看结果", flush=True)
                study = run(journal, plan, write_with=writer, tell=lambda t: print(t, flush=True))
            else:
                study = run(journal, study_id=args.study, write_with=writer,
                            tell=lambda t: print(t, flush=True))
            print("\n" + "\n".join(as_lines(overview(journal, study))))
            print(f"\n研究编号 {study}")
        elif args.command == "studies":
            for item in journal.list_campaigns():
                records = journal.list_artifacts(item["id"])
                if records and "plan" in records[0]["content"]:
                    print(f"{item['id']}  {overview(journal, item['id'])['status']}  {item['title']}")
        elif args.command == "report":
            print("\n".join(as_lines(overview(journal, args.study))))
        else:
            if not sys.stdin.isatty():
                raise StudyError("采用结论需要人在终端里确认，不能由程序代输")
            end = latest(journal.list_artifacts(args.study))
            print(end["text"] if end else "还没有结论")
            word = "采用" if args.accept else "不采用"
            if input(f"确认请输入“{word}”：").strip() != word:
                raise StudyError("没有确认，未记录")
            decide(journal, args.study, args.who, args.accept, args.reason)
            print("已记录")
    except StudyError as error:
        print(f"无法继续：{error}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\n已中断。用 research-loop studies 查编号，再用 resume 接着跑", file=sys.stderr)
        return 130
    return 0
