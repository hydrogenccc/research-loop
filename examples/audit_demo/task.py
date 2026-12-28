"""出题和打分：从 1000 条答过的客户提问里，找出和新提问意图相同的一条，相当于 RAG 的检索。智能体改不了这个文件。"""

import csv
import json
import random
import sys
from pathlib import Path

DATA = Path(__file__).parents[1] / "explore_demo" / "questions.csv"
START = {"dev": 1000, "test": 1100}  # 每批 100 道。开发题用来找改进，复验用没见过的题


def prepare(split, seed, input_dir, answer_dir):
    with DATA.open(encoding="utf-8") as file:
        rows = [(r["text"], r["category"]) for r in csv.DictReader(file)]
    random.Random(20261228).shuffle(rows)
    start = START[split] + int(seed) * 100
    history, batch = rows[:1000], rows[start:start + 100]
    data = {"history": [x for x, _ in history], "questions": [x for x, _ in batch]}
    Path(input_dir, "data.json").write_text(json.dumps(data), encoding="utf-8")
    truth = {"start": start, "history": [y for _, y in history], "batch": [y for _, y in batch]}
    Path(answer_dir, "truth.json").write_text(json.dumps(truth), encoding="utf-8")


def score(answer_dir, output_dir):
    truth = json.loads(Path(answer_dir, "truth.json").read_text(encoding="utf-8"))
    found = json.loads(Path(output_dir, "found.json").read_text(encoding="utf-8"))
    right = [0 <= i < 1000 and truth["history"][i] == want for i, want in zip(found, truth["batch"], strict=True)]
    # items 是每道题的得分，按题算证据时要用
    print(json.dumps({"accuracy": sum(right) / len(right), "items": {truth["start"] + i: int(ok) for i, ok in enumerate(right)}}))


{"prepare": prepare, "score": score}[sys.argv[1]](*sys.argv[2:])
