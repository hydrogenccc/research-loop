"""客服机器人的第一步：从帮助文章里，找出能回答提问的那一篇。"""

import json
from pathlib import Path

from rag.search import Search

with Path("articles.jsonl").open(encoding="utf-8") as lines:
    search = Search([json.loads(line) for line in lines])


def answer(question):
    """返回那篇文章的 id，和题目表的 answer 列对得上才算对。"""
    return search.find(question)
