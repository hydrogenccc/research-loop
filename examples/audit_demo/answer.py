"""把 agent.Search 接到题目表上：找出最像的那条老提问，返回它的意图，和标准答案一样才算对。"""

import csv

from agent import Search

with open("history.csv", encoding="utf-8") as file:
    HISTORY = list(csv.DictReader(file))
search = Search([row["question"] for row in HISTORY])


def answer(question):
    return HISTORY[search.find(question)]["answer"]
