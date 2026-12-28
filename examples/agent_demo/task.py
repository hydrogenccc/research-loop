"""出题和打分：客服意图识别，77 种意图。智能体看不到这个文件，也改不了。

400 条带答案的给智能体当参考；开发题 50 道，用来找改进；复验每批 40 道，都是没见过的。
"""

import csv
import json
import random
import sys
from pathlib import Path

DATA = Path(__file__).parents[1] / "explore_demo" / "questions.csv"
START, SIZE = {"dev": 400, "test": 600}, {"dev": 50, "test": 40}


def prepare(split, seed, input_dir, answer_dir):
    with DATA.open(encoding="utf-8") as file:
        rows = [(r["text"], r["category"]) for r in csv.DictReader(file)]
    random.Random(20261228).shuffle(rows)
    start = START[split] + int(seed) * SIZE[split]
    batch = rows[start:start + SIZE[split]]
    data = {"labels": sorted({y for _, y in rows}), "examples": rows[:400], "texts": [x for x, _ in batch]}
    Path(input_dir, "data.json").write_text(json.dumps(data), encoding="utf-8")
    Path(answer_dir, "truth.json").write_text(json.dumps({"split": split, "start": start, "batch": batch}), encoding="utf-8")


def score(answer_dir, output_dir):
    truth = json.loads(Path(answer_dir, "truth.json").read_text(encoding="utf-8"))
    results = json.loads(Path(output_dir, "answers.json").read_text(encoding="utf-8"))
    right = [r.get("answer") == y for r, (_, y) in zip(results, truth["batch"], strict=True)]
    # items 是每道题的得分，按题算证据时要用
    out = {"accuracy": sum(right) / len(right), "items": {truth["start"] + i: int(ok) for i, ok in enumerate(right)}}
    if truth["split"] == "dev":  # 写了 notes，提想法的模型就能看到错在哪。只给开发题的，复验用的题不能给
        wrong = [f"{x!r}：答 {str(r.get('answer') or r.get('error'))[:80]!r}，应为 {y!r}"
                 for r, ok, (x, y) in zip(results, right, truth["batch"]) if not ok]
        out["notes"] = f"{len(wrong)} 条答错，例如：\n" + "\n".join(wrong[:10])
    print(json.dumps(out, ensure_ascii=False))


{"prepare": prepare, "score": score}[sys.argv[1]](*sys.argv[2:])
