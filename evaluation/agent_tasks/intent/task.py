"""出题和打分：Banking77 的客户提问，77 种意图。智能体看不到这个文件，也改不了。

400 条带答案的给智能体当参考。开发题、复验用的题、最后核对用的题互不重叠。
"""

import csv
import json
import random
import sys
from pathlib import Path

RAW = next(p for p in Path(__file__).resolve().parents if (p / "data/eval/raw").is_dir()) / "data/eval/raw"
SIZE = {"dev": 50, "test": 40, "truth": 50}  # 每批几道
START = {"dev": 400, "test": 600, "truth": 5000}


def rows(rep):
    found = {}
    for name in ("bank_train.csv", "bank_test.csv"):
        with (RAW / name).open(encoding="utf-8") as file:
            found |= {r["text"].strip(): r["category"] for r in csv.DictReader(file)}
    everything = sorted(found.items())
    random.Random(20261228 + int(rep)).shuffle(everything)
    return everything


def prepare(rep, split, seed, input_dir, answer_dir):
    everything, start = rows(rep), START[split] + int(seed) * SIZE[split]
    batch = everything[start:start + SIZE[split]]
    data = {"labels": sorted({y for _, y in everything}), "examples": everything[:400], "texts": [x for x, _ in batch]}
    Path(input_dir, "data.json").write_text(json.dumps(data), encoding="utf-8")
    Path(answer_dir, "truth.json").write_text(json.dumps({"split": split, "start": start, "batch": batch}), encoding="utf-8")


def score(answer_dir, output_dir):
    truth = json.loads(Path(answer_dir, "truth.json").read_text(encoding="utf-8"))
    results = json.loads(Path(output_dir, "answers.json").read_text(encoding="utf-8"))
    right = [r.get("answer") == y for r, (_, y) in zip(results, truth["batch"], strict=True)]
    out = {"accuracy": sum(right) / len(right), "items": {truth["start"] + i: int(ok) for i, ok in enumerate(right)}}
    if truth["split"] == "dev":  # 只有开发题的错例给提想法的一方看
        wrong = [f"{x!r}：答 {str(r.get('answer') or r.get('error'))[:80]!r}，应为 {y!r}"
                 for r, ok, (x, y) in zip(results, right, truth["batch"]) if not ok]
        out["notes"] = f"{len(wrong)} 条答错，例如：\n" + "\n".join(wrong[:10])
    print(json.dumps(out, ensure_ascii=False))


{"prepare": prepare, "score": score}[sys.argv[1]](*sys.argv[2:])
