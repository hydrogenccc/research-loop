import unittest

from research_loop.source import follow, mentioned, module_file, parameters

FILES = {
    "agent.py": "import json, rules\nfrom tools.search import find\nfrom pkg import helper\n",
    "rules.py": "def f():\n    import late\n",  # 写在函数里的引用也要跟
    "late.py": "",
    "tools/search.py": "from . import index\nfrom ..shared import x\n",
    "tools/index.py": "", "shared.py": "",
    "pkg/__init__.py": "from .core import run\n", "pkg/core.py": "", "pkg/helper.py": "import not_here\n",
    "src/app/agent.py": "from app.prompts import P\n", "src/app/__init__.py": "", "src/app/prompts.py": "",
    "other.py": "", "broken.py": "import rules\ndef"}


class SourceTest(unittest.TestCase):
    def found(self, *starts):
        return set(follow(starts, FILES.get))

    def test_follows_every_way_of_importing(self):
        self.assertEqual(self.found("agent.py"), {"agent.py", "rules.py", "late.py", "tools/search.py", "tools/index.py", "shared.py",
                                                  "pkg/__init__.py", "pkg/core.py", "pkg/helper.py"})
        self.assertEqual(self.found("src/app/agent.py"), {"src/app/agent.py", "src/app/__init__.py", "src/app/prompts.py"})
        self.assertEqual(self.found("broken.py", "没有这个.py"), {"broken.py"})

    def test_finds_the_file_of_a_module(self):
        self.assertEqual([module_file(m, FILES.get) for m in ("agent", "pkg", "pkg.core", "app.agent", "requests")],
                         ["agent.py", "pkg/__init__.py", "pkg/core.py", "src/app/agent.py", None])

    def test_files_named_in_the_code(self):
        code = 'open("prompts/a.txt")\nPath("kb") / f"{name}.json"\n"""说明见 README.md"""\n'
        self.assertEqual(mentioned({"agent.py": code, "说明.md": '"b.txt"'}), {"prompts", "a.txt", "kb", ".json", "说明见 README.md"})

    def test_parameters_of_a_function(self):
        code = ("def answer(a): pass\n@retry\nasync def answer(question, ask, *, style='x', gold): pass\n"
                "def loose(question, **rest): pass\nmade = make()\n")
        self.assertEqual(parameters(code, "answer"), (["question", "ask", "gold"], ["question", "ask", "style", "gold"], False))
        self.assertEqual(parameters(code, "loose"), (["question"], ["question"], True))
        self.assertIsNone(parameters(code, "made"))


if __name__ == "__main__":
    unittest.main()
