"""命令行：research-loop audit 计划 起点..终点。"""

from __future__ import annotations

import argparse
import os
import sys
from importlib.metadata import version
from pathlib import Path

from research_loop import AuditError
from research_loop.audit import audit
from research_loop.plan import load
from research_loop.report import as_html, as_json, as_markdown, as_text
from research_loop.store import Store

AGAIN = "再跑一次同样的命令，就会接着来，跑过的不会重来"


def main(argv=None):
    """返回退出码：0 是检查完了，1 是没达到 --require 的要求，2 是没能检查完，130 是用户中断。"""
    args = _arguments(argv)

    def tell(text):  # 过程写到标准错误，标准输出只放结果
        print(text, file=sys.stderr, flush=True)
    try:
        plan, history = load(args.plan, args.span)
        place = history.root / ".research-loop"
        store = Store(args.db or place / "store.sqlite3")
        if args.before:
            store.remember(args.before.read_text(encoding="utf-8"))
        if args.budget and not (plan.model.get("prices") or any("price" in one for one in (*plan.tools.values(), plan.model.get("embedding", {}), plan.model.get("rerank", {})))):
            raise AuditError("用 --budget 之前，要在计划的 model 里写明 prices（每百万 token 的价格），不然算不出花了多少")
        report = audit(plan, history, store, not args.no_isolation, tell, args.budget, args.require)
        page = args.html or place / "report.html"
        for path, text in ((page, as_html(report)), (args.summary, as_markdown(report) if args.summary else "")):
            if path:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
        tell("")
        print(as_json(report) if args.json else as_text(report), flush=True)
        tell(f"\n网页报告：{os.path.relpath(page)}")
        return int(report.passed is False)
    except AuditError as error:
        tell(f"没法检查：{error}")
    except (OSError, RuntimeError) as error:  # 断网、余额不足、模型服务出故障等，和被检查的代码无关
        tell(f"停下来了：{error}。{'' if AGAIN[:3] in str(error) else f'处理好以后，{AGAIN}'}")
    except KeyboardInterrupt:
        tell(f"\n停下来了。{AGAIN}")
        return 130
    return 2


def _arguments(argv):
    parser = argparse.ArgumentParser(prog="research-loop", description="AI 改了你的智能体，改动真的有用吗？换它没见过的题，把每一版重考一遍。")
    parser.add_argument("--version", action="version", version=version("research-loop"))
    commands = parser.add_subparsers(dest="command", metavar="audit")
    one = commands.add_parser("audit", help="重考一串提交：整体真的变好了吗，哪几处真有用，停在哪一版就够了")
    one.add_argument("plan", type=Path, metavar="计划", help="比如 plan.json")
    one.add_argument("span", metavar="起点..终点", help="要检查的提交，比如 main..HEAD。起点是改动之前的那个提交")
    one.add_argument("--budget", type=float, metavar="钱", help="最多花多少，和计划里的 prices 用同一种货币。不写就用计划里的")
    one.add_argument("--require", choices=["better", "no-worse"], default="",
                     help="合并的要求，没达到就返回 1，给 CI 用。better：要证明整体变好；no-worse：要证明整体最多差 3 个百分点（计划里的 margin）")
    one.add_argument("--html", type=Path, metavar="文件", help="网页报告写到哪，默认是仓库里的 .research-loop/report.html")
    one.add_argument("--summary", type=Path, metavar="文件", help="另写一份 Markdown，适合贴到 PR 里")
    one.add_argument("--json", action="store_true", help="结果用 JSON 输出，给别的程序读")
    one.add_argument("--db", type=Path, metavar="文件", help="记录存在哪，默认是仓库里的 .research-loop/store.sqlite3")
    one.add_argument("--before", type=Path, metavar="文件", help="以前的 PR 评论，存成一个文件。从里面数这些题考过几次，给 CI 用")
    one.add_argument("--no-isolation", action="store_true", help="不隔离，直接运行 AI 写的代码。它能读写你的文件，只在一次性的机器上用")
    args = parser.parse_args(argv)
    if not args.command:  # 什么都没写，就把用法都列出来
        one.print_help(sys.stderr)
        sys.exit(2)
    return args


if __name__ == "__main__":
    sys.exit(main())
