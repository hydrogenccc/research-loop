"""出题和打分。智能体看不到这个文件，也改不了。

固定留出 40% 作测试集，其余的每个种子重新划分训练和验证。
"""

import csv
import json
import random
import sys
from pathlib import Path


def prepare(split, seed, input_dir, answer_dir):
    with Path(__file__).with_name("questions.csv").open(encoding="utf-8") as file:
        rows = [(r["text"], r["category"]) for r in csv.DictReader(file)]
    random.Random(20261225).shuffle(rows)
    cut = int(len(rows) * 0.6)
    pool, test = rows[:cut], rows[cut:]
    random.Random(int(seed)).shuffle(pool)
    train, exam = pool[:600], pool[600:] if split == "dev" else test
    data = {"x_train": [x for x, _ in train], "y_train": [y for _, y in train], "x_eval": [x for x, _ in exam]}
    (Path(input_dir) / "data.json").write_text(json.dumps(data), encoding="utf-8")
    (Path(answer_dir) / "y.json").write_text(json.dumps([y for _, y in exam]), encoding="utf-8")


def score(answer_dir, output_dir):
    truth = json.loads((Path(answer_dir) / "y.json").read_text(encoding="utf-8"))
    guess = json.loads((Path(output_dir) / "pred.json").read_text(encoding="utf-8"))
    if not isinstance(guess, list) or len(guess) != len(truth):
        sys.exit(f"pred.json 应是长度 {len(truth)} 的数组")
    print(json.dumps({"accuracy": sum(g == t for g, t in zip(guess, truth)) / len(truth)}))


{"prepare": prepare, "score": score}[sys.argv[1]](*sys.argv[2:])
