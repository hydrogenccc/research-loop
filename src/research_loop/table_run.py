"""逐题调用要改的函数。在隔离环境里运行，所以只用标准库；由 table.prepare 复制到题目文件夹，AI 改不了。"""

import importlib
import inspect
import json
import os
import sys
import threading
from array import array
from base64 import b64decode
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen


def ask(prompt, **options):
    """问模型，返回回答的文字。prompt 是一句话或消息列表，options 可以写 temperature、max_tokens 等。"""
    if "OPENAI_MODEL" not in os.environ:
        raise RuntimeError("计划里没有写 model，不能用 ask")
    messages = prompt if isinstance(prompt, list) else [{"role": "user", "content": prompt}]
    return _post("/chat/completions", {"model": os.environ["OPENAI_MODEL"], "messages": messages, "temperature": 0, **options})["choices"][0]["message"]["content"]


def embed(texts):
    """算向量。给一段文字，返回一组小数；给一组文字，返回一组向量，顺序和文字一样。一次给多少段都行。"""
    if "OPENAI_EMBEDDING_MODEL" not in os.environ:
        raise RuntimeError("计划的 model 里没有写 embedding，不能用 embed")
    many, found = [texts] if isinstance(texts, str) else list(texts), []
    for start in range(0, len(many), 500):
        body = {"model": os.environ["OPENAI_EMBEDDING_MODEL"], "input": many[start:start + 500], "encoding_format": "base64"}
        found += [array("f", b64decode(row["embedding"])).tolist() for row in _post("/embeddings", body)["data"]]
    return found[0] if isinstance(texts, str) else found


def rerank(question, texts):
    """给每段文字打分，看它和问题有多相关。返回一组小数，顺序和文字一样，越大越相关。"""
    if "OPENAI_RERANK_MODEL" not in os.environ:
        raise RuntimeError("计划的 model 里没有写 rerank，不能用 rerank")
    texts = list(texts)
    scores = [float("-inf")] * len(texts)
    if texts:
        body = {"model": os.environ["OPENAI_RERANK_MODEL"], "query": question, "documents": texts, "top_n": len(texts)}
        for row in _post("/rerank", body)["results"]:
            scores[row["index"]] = row["relevance_score"]
    return scores


def _post(path, body):
    request = Request(os.environ["OPENAI_BASE_URL"] + path, json.dumps(body).encode(),
                      {"Authorization": "Bearer " + os.environ["OPENAI_API_KEY"], "Content-Type": "application/json"})
    try:
        with urlopen(request) as response:  # 整次运行有时限，这里不另设
            return json.load(response)
    except HTTPError as error:  # 窗口会写明为什么拒绝，只有状态码的话看不懂
        raise RuntimeError(f"{error.code} {json.load(error)['error']['message']}") from None


class Settle:
    """异步函数返回的不是答案，要等它做完。都放进同一个循环里等，它们才能共用一个客户端。"""

    def __init__(self):
        self.lock, self.loop = threading.Lock(), None

    def __call__(self, found):
        if not inspect.isawaitable(found):
            return found
        import asyncio

        async def wait():
            return await found
        with self.lock:
            if self.loop is None:
                self.loop = asyncio.new_event_loop()
                threading.Thread(target=self.loop.run_forever, daemon=True).start()
        return asyncio.run_coroutine_threadsafe(wait(), self.loop).result()


def main(input_dir, output_dir, call, _seed):
    module, _, name = call.rpartition(".")
    here = Path.cwd()
    beside = here.joinpath(*module.split(".")[:-1])  # 入口所在的文件夹。不是包的话，里面的文件会直接互相引用
    sys.path[:0] = dict.fromkeys(map(str, [here, here / "src", *([] if (beside / "__init__.py").exists() else [beside])]))
    function, settle = getattr(importlib.import_module(module), name), Settle()
    takes = inspect.signature(function).parameters
    takes_all = any(p.kind is p.VAR_KEYWORD for p in takes.values())

    def one(row):
        try:
            return {"answer": settle(function(**{k: v for k, v in (row | {"ask": ask, "embed": embed, "rerank": rerank}).items() if takes_all or k in takes}))}
        except Exception as error:  # 一道题出错，只算这一道没答对
            return {"error": f"{type(error).__name__}: {error}"[:300]}

    rows = json.loads(Path(input_dir, "questions.json").read_text(encoding="utf-8"))
    with ThreadPoolExecutor(12 if "OPENAI_API_KEY" in os.environ else 1) as pool:
        replies = list(pool.map(one, rows))
    if all("error" in reply for reply in replies):
        sys.exit(f"每道题都出错，比如 {replies[0]['error']}")
    Path(output_dir, "answers.json").write_text(json.dumps(replies, ensure_ascii=False, default=str), encoding="utf-8")


main(*sys.argv[1:])
