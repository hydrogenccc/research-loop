"""把每个问题交给 agent.answer，执行它给出的 SQL，几个问题同时答。锁定不让改。"""

import json
import sqlite3
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import agent
from ask import ask

given = Path(sys.argv[1])
data = json.loads((given / "data.json").read_text(encoding="utf-8"))


def database(name):
    """只读，每条查询最多 5 秒、1000 行。"""
    def query(sql):
        connection = sqlite3.connect(f"file:{given / name}.sqlite?mode=ro&immutable=1", uri=True)
        connection.text_factory = lambda raw: raw.decode(errors="replace")
        end = time.monotonic() + 5
        connection.set_progress_handler(lambda: time.monotonic() > end, 10_000)
        try:
            return connection.execute(sql).fetchmany(1000)
        finally:
            connection.close()
    return query


def one(item):
    query, sql = database(item["db"]), None
    try:
        sql = agent.answer(item["question"], item["hint"], data["tables"][item["db"]], ask, query)
        return {"sql": sql, "rows": query(sql)}
    except Exception as error:  # 一题出错只算这一题答错
        return {"sql": sql, "rows": None, "error": f"{type(error).__name__}: {error}"[:200]}


with ThreadPoolExecutor(12) as pool:
    results = list(pool.map(one, data["questions"]))
Path(sys.argv[2], "answers.json").write_text(json.dumps(results, default=str), encoding="utf-8")
