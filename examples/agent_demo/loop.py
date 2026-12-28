"""把每条提问交给 agent.answer，几条同时答。锁定不让改。"""

import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import agent
from ask import ask

data = json.loads(Path(sys.argv[1], "data.json").read_text(encoding="utf-8"))


def one(text):
    try:
        return {"answer": agent.answer(text, data["labels"], data["examples"], ask)}
    except Exception as error:  # 一条出错只算这一条答错
        return {"answer": None, "error": f"{type(error).__name__}: {error}"[:200]}


with ThreadPoolExecutor(12) as pool:
    results = list(pool.map(one, data["texts"]))
Path(sys.argv[2], "answers.json").write_text(json.dumps(results, default=str), encoding="utf-8")
