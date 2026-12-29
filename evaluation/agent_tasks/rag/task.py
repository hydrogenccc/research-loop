"""出题和打分：从 3003 篇英文帮助文章里，找出能回答客户提问的那一篇，是 RAG 的检索部分。

数据是 WixQA。知识库取其中不超过 4000 个字符的文章，每篇正好有一道题，找到的就是出题用的那一篇才算对。
智能体看不到这个文件，也改不了。开发题、复验用的题、最后核对用的题互不重叠。
"""

import json
import random
import sys
from pathlib import Path

RAW = next(p for p in Path(__file__).resolve().parents if (p / "data/eval/wixqa").is_dir()) / "data/eval/wixqa"
LONGEST = 4000
SIZE = {"dev": 100, "test": 100, "truth": 300}  # 每批几道
START = {"dev": 0, "test": 100, "truth": 1800}


def load(name):
    with (RAW / name).open(encoding="utf-8") as file:
        return [json.loads(line) for line in file]


def prepare(rep, split, seed, input_dir, answer_dir):
    kept = [row for row in load("wix_kb_corpus/wix_kb_corpus.jsonl") if row["article_type"] == "article" and len(row["contents"]) <= LONGEST]
    number = {row["id"]: i for i, row in enumerate(kept)}
    pairs = [(row["question"], number[row["article_ids"][0]]) for row in load("wixqa_synthetic/test.jsonl") if row["article_ids"][0] in number]
    random.Random(20261229 + int(rep)).shuffle(pairs)
    start = START[split] + int(seed) * SIZE[split]
    batch = pairs[start:start + SIZE[split]]
    docs = [{"id": i, "title": row["title"], "text": row["contents"]} for i, row in enumerate(kept)]
    Path(input_dir, "data.json").write_text(json.dumps({"docs": docs, "questions": [question for question, _ in batch]}), encoding="utf-8")
    truth = {"split": split, "start": start, "titles": [doc["title"] for doc in docs], "batch": batch}
    Path(answer_dir, "truth.json").write_text(json.dumps(truth), encoding="utf-8")


def score(answer_dir, output_dir):
    truth = json.loads(Path(answer_dir, "truth.json").read_text(encoding="utf-8"))
    found, titles = json.loads(Path(output_dir, "found.json").read_text(encoding="utf-8")), truth["titles"]
    right = [got == want for got, (_, want) in zip(found, truth["batch"], strict=True)]
    out = {"accuracy": sum(right) / len(right), "items": {truth["start"] + i: int(ok) for i, ok in enumerate(right)}}
    if truth["split"] == "dev":  # 只有开发题的错例给提想法的一方看
        wrong = [f"提问 {question!r}，找到的是《{titles[got] if got is not None else '没有'}》，应该是《{titles[want]}》"
                 for ok, got, (question, want) in zip(right, found, truth["batch"]) if not ok]
        out["notes"] = f"{len(wrong)} 道找错，例如：\n" + "\n".join(wrong[:12])
    print(json.dumps(out, ensure_ascii=False))


{"prepare": prepare, "score": score}[sys.argv[1]](*sys.argv[2:])
