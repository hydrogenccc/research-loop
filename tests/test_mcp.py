"""真的启动一个子进程，通过标准输入输出调用工具。"""

import asyncio
import json
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from research_loop.mcp_server import inside

try:
    from mcp import Client, StdioServerParameters
except ModuleNotFoundError:
    Client = None

ROOT = Path(__file__).resolve().parents[1] / "examples"


class PathTest(unittest.TestCase):
    def test_cannot_leave_root(self):
        with TemporaryDirectory() as directory:
            root = Path(directory) / "root"
            (root / "runs").mkdir(parents=True)
            secret = Path(directory) / "secret.json"
            secret.write_text("{}")
            (root / "link.json").symlink_to(secret)
            (root / "runs" / "link.json").symlink_to(secret)
            for name in ("../secret.json", str(secret), "link.json", "runs", "none.json"):
                with self.subTest(name), self.assertRaises(ValueError):
                    inside(root, name)


@unittest.skipIf(Client is None, "没有安装 mcp")
class ServerTest(unittest.TestCase):
    def session(self, work):
        async def main():
            server = StdioServerParameters(
                command=sys.executable, args=["-m", "research_loop.mcp_server", "--root", str(ROOT)])
            async with Client(server) as client:
                return await work(client)
        return asyncio.run(asyncio.wait_for(main(), 30))

    def test_only_read_only_checks_are_exposed(self):
        tools = self.session(lambda c: c.list_tools()).tools
        self.assertEqual({t.name for t in tools}, {"check_experiment_claim", "check_expense_draft"})
        self.assertTrue(all(t.annotations.read_only_hint for t in tools))

    def test_calls_and_errors(self):
        draft = json.loads((ROOT / "expense_demo/claim.json").read_text(encoding="utf-8"))["draft"]

        async def work(client):
            return [await client.call_tool(name, arguments) for name, arguments in (
                ("check_experiment_claim", {"runs": "check_demo/runs.csv", "claim": "new > base",
                                            "metric": "accuracy", "reported": {"new": "0.885"}}),
                ("check_expense_draft", {"material": "expense_demo/claim.json", "draft": draft}),
                ("check_expense_draft", {"material": "../pyproject.toml", "draft": draft}),
                ("check_expense_draft", {"material": "expense_demo/claim.json", "draft": {}}),
            )]
        claim, expense, outside, malformed = self.session(work)
        self.assertEqual(claim.structured_content["verdict"], "证据不足")
        self.assertEqual(len(claim.structured_content["problems"]), 1)
        self.assertEqual(expense.structured_content["verdict"], "需要改")
        self.assertTrue(outside.is_error and malformed.is_error)
        self.assertIn("draft.lines", malformed.content[0].text)


if __name__ == "__main__":
    unittest.main()
