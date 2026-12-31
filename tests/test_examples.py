"""示例随时要能跑：计划读得进来，题目的答案在知识库里都找得到。"""

import csv
import json
import unittest
from pathlib import Path

from research_loop.plan import load_plan

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


class ExampleTest(unittest.TestCase):
    def test_every_plan_loads(self):
        for name in ("audit_demo", "agent_demo", "rag_demo", "explore_demo"):
            with self.subTest(name):
                load_plan(EXAMPLES / name / "plan.json")

    def test_every_answer_is_an_article(self):
        with (EXAMPLES / "rag_demo/articles.jsonl").open(encoding="utf-8") as file:
            articles = [json.loads(line)["id"] for line in file]
        with (EXAMPLES / "rag_demo/questions.csv").open(encoding="utf-8", newline="") as file:
            answers = [row["answer"] for row in csv.DictReader(file)]
        self.assertEqual((len(articles), len(set(articles))), (3003, 3003))
        self.assertEqual((len(answers), set(answers) - set(articles)), (2903, set()))


if __name__ == "__main__":
    unittest.main()
