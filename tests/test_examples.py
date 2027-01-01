"""示例随时要能跑：计划读得进来，题目的答案在知识库里都找得到。"""

import csv
import json
import unittest
from pathlib import Path

from research_loop.plan import load

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


def answers(name):
    with (EXAMPLES / name).open(encoding="utf-8", newline="") as file:
        return [row["answer"] for row in csv.DictReader(file)]


class ExampleTest(unittest.TestCase):
    def test_every_plan_loads(self):
        for name, size in (("audit_demo", 1980), ("agent_demo", 500), ("rag_demo", 2903)):
            with self.subTest(name):
                self.assertEqual(load(EXAMPLES / name / "plan.json", "HEAD..HEAD")[0].size, size)

    def test_every_answer_can_be_found(self):
        with (EXAMPLES / "rag_demo/articles.jsonl").open(encoding="utf-8") as file:
            articles = [json.loads(line)["id"] for line in file]
        self.assertEqual((len(articles), len(set(articles))), (3003, 3003))
        self.assertLessEqual(set(answers("rag_demo/questions.csv")), set(articles))
        self.assertLessEqual(set(answers("agent_demo/questions.csv")), set(answers("agent_demo/examples.csv")))


if __name__ == "__main__":
    unittest.main()
