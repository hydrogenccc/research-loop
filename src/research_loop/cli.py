"""命令行入口：检查已有结果、比较两种方法、让智能体找改进。"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

from research_loop.check import CheckError, check
from research_loop.check_report import as_dict, as_html, as_text
from research_loop.journal import DEFAULT, Journal
from research_loop.study_cli import add_commands, handle


COLUMNS = {"method": "方法", "seed": "种子", "dataset": "数据集", "status": "状态"}


def _pairs(items, option, shape):
    pairs = {}
    for item in items:
        name, separator, value = item.rpartition("=")
        if not separator or not name.strip() or not value.strip():
            raise CheckError(f"{option} 要写成 {shape}，收到的是 {item}")
        pairs[name.strip()] = value.strip()
    return pairs


def run_check(args) -> int:
    """0 表示成立且没有问题，1 表示有问题，2 表示输入需要修改。"""
    try:
        report = check(args.runs, args.claim, args.metric, args.lower_is_better,
                       args.dataset, _pairs(args.reported, "--reported", "方法=数字"),
                       _pairs(args.where, "--where", "字段=取值"),
                       {kind: getattr(args, f"{kind}_col") for kind in COLUMNS
                        if getattr(args, f"{kind}_col")}, args.logs, args.looks)
    except CheckError as error:
        print(f"无法检查：{error}", file=sys.stderr)
        return 2
    if args.html:
        created = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M %Z")
        args.html.parent.mkdir(parents=True, exist_ok=True)
        args.html.write_text(as_html(report, created), encoding="utf-8")
    if args.json:
        print(json.dumps(as_dict(report), ensure_ascii=False, indent=2))
    else:
        print(as_text(report))
        if args.html:
            print(f"\n报告已写入 {args.html}")
    return 0 if report.clean else 1


def main() -> None:
    parser = argparse.ArgumentParser(prog="research-loop")
    parser.add_argument("--db", type=Path, default=DEFAULT, help="记录放在哪，默认 %(default)s")
    commands = parser.add_subparsers(dest="command", required=True)

    checker = commands.add_parser("check", help="检查实验记录是否支持“A 比 B 好”")
    checker.add_argument("runs", type=Path, help="CSV、JSON、JSONL 文件，或放这些文件的文件夹")
    checker.add_argument("--claim", required=True, help='"A > B" 或 "A 比 B 好"，都表示 A 更好')
    checker.add_argument("--metric", required=True, help="指标字段名，比如 accuracy")
    checker.add_argument("--lower-is-better", action="store_true", help="指标越低越好，比如 loss")
    checker.add_argument("--dataset", help="只检查一个数据集")
    checker.add_argument("--reported", action="append", default=[], metavar="方法=数字",
                         help="你在报告里写的数字，可以写多次")
    checker.add_argument("--where", action="append", default=[], metavar="字段=取值",
                         help="只看某种配置的记录，可以写多次")
    for kind, label in COLUMNS.items():
        checker.add_argument(f"--{kind}-col", metavar="列名", help=f"{label}在哪一列，默认自动识别")
    checker.add_argument("--looks", type=int, default=1, metavar="次数",
                         help="边加种子边看结果时，总共打算看几次；次数越多标准越严")
    checker.add_argument("--logs", type=Path,
                         help="训练日志文件夹，用来找出跑过但没写进结果表的运行")
    checker.add_argument("--html", type=Path, help="另存一页 HTML 报告")
    checker.add_argument("--json", action="store_true", help="输出 JSON，方便接入其他程序")

    add_commands(commands)

    args = parser.parse_args()
    if args.command == "check":
        sys.exit(run_check(args))
    sys.exit(handle(args, Journal(args.db)))


if __name__ == "__main__":
    main()
