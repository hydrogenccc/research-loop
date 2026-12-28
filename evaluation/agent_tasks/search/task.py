"""出题和打分：从 1000 条答过的客户提问里，找出和新提问意图相同的一条，相当于 RAG 的检索。

数据是 Banking77 的训练部分，77 种意图。测试部分没有用，留给 examples/audit_demo。
智能体看不到这个文件，也改不了。开发题、复验用的题、最后核对用的题互不重叠。
"""

import csv
import json
import random
import sys
from pathlib import Path

RAW = next(p for p in Path(__file__).resolve().parents if (p / "data/eval/raw").is_dir()) / "data/eval/raw"
SIZE = {"dev": 100, "test": 100, "truth": 300}  # 每批几道
START = {"dev": 1000, "test": 1100, "truth": 3000}


def rows(rep):
    with (RAW / "bank_train.csv").open(encoding="utf-8") as file:
        everything = sorted({r["text"].strip(): r["category"] for r in csv.DictReader(file)}.items())
    random.Random(20261228 + int(rep)).shuffle(everything)
    return everything


def prepare(rep, split, seed, input_dir, answer_dir):
    everything, start = rows(rep), START[split] + int(seed) * SIZE[split]
    history, batch = everything[:1000], everything[start:start + SIZE[split]]
    data = {"history": [x for x, _ in history], "questions": [x for x, _ in batch]}
    Path(input_dir, "data.json").write_text(json.dumps(data), encoding="utf-8")
    truth = {"split": split, "start": start, "history": history, "batch": batch}
    Path(answer_dir, "truth.json").write_text(json.dumps(truth), encoding="utf-8")


def score(answer_dir, output_dir):
    truth = json.loads(Path(answer_dir, "truth.json").read_text(encoding="utf-8"))
    history = truth["history"]
    found = [history[i] if 0 <= i < len(history) else [None, None]
             for i in json.loads(Path(output_dir, "found.json").read_text(encoding="utf-8"))]
    right = [got == want for (_, got), (_, want) in zip(found, truth["batch"], strict=True)]
    out = {"accuracy": sum(right) / len(right), "items": {truth["start"] + i: int(ok) for i, ok in enumerate(right)}}
    if truth["split"] == "dev":  # 只有开发题的错例给提想法的一方看
        wrong = [f"提问 {x!r}，找到的是 {text!r}，说的不是一件事。应该找到的例如 {next((t for t, c in history if c == want), None)!r}"
                 for ok, (x, want), (text, _) in zip(right, truth["batch"], found) if not ok]
        out["notes"] = f"{len(wrong)} 条找错，例如：\n" + "\n".join(wrong[:12])
    print(json.dumps(out, ensure_ascii=False))


{"prepare": prepare, "score": score}[sys.argv[1]](*sys.argv[2:])
