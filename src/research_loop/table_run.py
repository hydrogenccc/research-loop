"""逐题调用要改的函数。在隔离环境里运行，所以只用标准库；由 table.prepare 复制到题目文件夹，AI 改不了。"""

import importlib
import inspect
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.request import Request, urlopen


def ask(prompt, **options):
    """问模型，返回回答的文字。prompt 是一句话或消息列表，options 可以写 temperature、max_tokens 等。"""
    if "OPENAI_MODEL" not in os.environ:
        raise RuntimeError("计划里没有写 model，不能用 ask")
    messages = prompt if isinstance(prompt, list) else [{"role": "user", "content": prompt}]
    body = {"model": os.environ["OPENAI_MODEL"], "messages": messages, "temperature": 0, **options}
    request = Request(os.environ["OPENAI_BASE_URL"] + "/chat/completions", json.dumps(body).encode(),
                      {"Authorization": "Bearer " + os.environ["OPENAI_API_KEY"], "Content-Type": "application/json"})
    with urlopen(request, timeout=100) as response:
        return json.load(response)["choices"][0]["message"]["content"]


def main(input_dir, output_dir, call, _seed):
    sys.path.insert(0, os.getcwd())
    module, _, name = call.rpartition(".")
    function = getattr(importlib.import_module(module), name)
    takes = inspect.signature(function).parameters
    takes_all = any(p.kind is p.VAR_KEYWORD for p in takes.values())

    def one(row):
        try:
            return {"answer": function(**{k: v for k, v in (row | {"ask": ask}).items() if takes_all or k in takes})}
        except Exception as error:  # 一道题出错，只算这一道没答对
            return {"error": f"{type(error).__name__}: {error}"[:300]}

    rows = json.loads(Path(input_dir, "questions.json").read_text(encoding="utf-8"))
    with ThreadPoolExecutor(12 if "OPENAI_MODEL" in os.environ else 1) as pool:
        replies = list(pool.map(one, rows))
    if all("error" in reply for reply in replies):
        sys.exit(f"每道题都出错，比如 {replies[0]['error']}")
    Path(output_dir, "answers.json").write_text(json.dumps(replies, ensure_ascii=False, default=str), encoding="utf-8")


main(*sys.argv[1:])
