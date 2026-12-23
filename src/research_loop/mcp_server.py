"""把两种验收做成 MCP 工具，供编程智能体调用。

只有检查，没有批准和写入。原始记录和票据由程序从 root 文件夹读取，不接受智能体转述。
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from research_loop.check import CheckError, check
from research_loop.check_report import as_dict
from research_loop.expense import ExpenseError, review

INSTRUCTIONS = ("写出“A 比 B 好”或提交报销草稿之前先用这里的工具检查。结果不是“成立”或“可交人工复核”时，"
                "如实转述原因，不要改写成肯定的结论。批准和提交只能由人完成。")


def inside(root, name):
    """返回 root 里的路径。跳出 root 的路径和指向外面的链接都拒绝。"""
    root = Path(root).resolve()
    path = (root / name).resolve()
    if not path.is_relative_to(root):
        raise ValueError(f"只能读取 {root} 里的文件")
    if not path.exists():
        raise ValueError(f"找不到 {name}")
    if path.is_dir() and any(not p.resolve().is_relative_to(root) for p in path.rglob("*")):
        raise ValueError(f"{name} 里有指向外部的链接")
    return path


def build(root):
    from mcp.server import MCPServer
    from mcp.server.mcpserver.exceptions import ToolError
    from mcp.types import ToolAnnotations

    server = MCPServer("evidence-check", instructions=INSTRUCTIONS)
    read_only = ToolAnnotations(read_only_hint=True, open_world_hint=False)

    @server.tool(annotations=read_only)
    def check_experiment_claim(
        runs: str, claim: str, metric: str, lower_is_better: bool = False,
        dataset: str | None = None, reported: dict[str, str] | None = None,
        where: dict[str, str] | None = None, logs: str | None = None,
    ) -> dict[str, Any]:
        """检查实验记录是否支持“A > B”。

        runs 是记录文件或文件夹，claim 写成 "A > B"。reported 是准备写进报告的数字，
        如 {"A": "0.91"}。logs 是训练日志文件夹，用来找出没有上报的运行。
        """
        try:
            report = check(inside(root, runs), claim, metric, lower_is_better, dataset, reported,
                           where, logs=inside(root, logs) if logs else None)
        except (CheckError, ValueError) as error:
            raise ToolError(str(error)) from error
        result = as_dict(report)
        for item in result["comparisons"]:
            item["run_count"] = len(item.pop("runs"))
        return result

    @server.tool(annotations=read_only)
    def check_expense_draft(material: str, draft: dict[str, Any]) -> dict[str, Any]:
        """对照票据检查报销草稿。

        material 是票据和制度的 JSON 文件。draft 含 lines 和 total，每行有 category、amount、
        evidence（票据 id 数组）。看不清的金额不要猜。少报要由本人写进材料，草稿里的理由不算。
        """
        try:
            case = json.loads(inside(root, material).read_text(encoding="utf-8"))
            if not isinstance(case, dict):
                raise ExpenseError("票据文件必须是 JSON 对象")
            return review(case | {"draft": draft})
        except (ExpenseError, ValueError, OSError) as error:
            raise ToolError(str(error)) from error

    return server


def main():
    parser = argparse.ArgumentParser(description="以 MCP 工具提供实验结论和报销草稿的检查")
    parser.add_argument("--root", type=Path, default=Path.cwd(), help="允许读取的文件夹")
    args = parser.parse_args()
    if not args.root.is_dir():
        parser.error(f"找不到文件夹 {args.root}")
    try:
        server = build(args.root)
    except ModuleNotFoundError as error:
        if error.name != "mcp":
            raise
        parser.error("需要先安装 MCP 支持：uv sync --locked --extra mcp")
    server.run()


if __name__ == "__main__":
    main()
