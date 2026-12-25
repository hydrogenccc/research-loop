"""意图识别和检索两个任务的出题和打分。划分方式和 task.py 相同。

检索的段落固定不变，换的是问题。
"""

import csv
import json
import sys
from pathlib import Path

import numpy as np

RAW = Path(__file__).resolve().parents[2] / "data" / "eval" / "raw"
POOL, HALF, TOP = 1200, 600, 10


def load(name):
    if name == "intent":
        rows = [r for part in ("train", "test")
                for r in csv.DictReader((RAW / f"bank_{part}.csv").open(encoding="utf-8"))]
        return [r["text"] for r in rows], [r["category"] for r in rows], {}
    passages, x, y = [], [], []
    for article in json.loads((RAW / "squad.json").read_text(encoding="utf-8"))["data"]:
        for paragraph in article["paragraphs"]:
            x += [q["question"] for q in paragraph["qas"]]
            y += [len(passages)] * len(paragraph["qas"])
            passages.append(paragraph["context"])
    return x, y, {"passages": passages}


def prepare(name, rep, split, seed, input_dir, answer_dir):
    x, y, extra = load(name)
    order = np.random.RandomState(1000 + int(rep)).permutation(len(y))
    pool, test, rest = order[:POOL], order[POOL:POOL + 3000], order[POOL + 3000:]
    rng = np.random.RandomState(int(seed))
    if split == "truth":
        chosen = rng.choice(rest, HALF + 3000, replace=False)
        train, exam = chosen[:HALF], chosen[HALF:]
    else:
        shuffled = rng.permutation(pool)
        train, exam = shuffled[:HALF], shuffled[HALF:] if split == "dev" else test
    data = extra | {"x_train": [x[i] for i in train], "y_train": [y[i] for i in train], "x_eval": [x[i] for i in exam]}
    (Path(input_dir) / "data.json").write_text(json.dumps(data), encoding="utf-8")
    (Path(answer_dir) / "y.json").write_text(json.dumps([y[i] for i in exam]), encoding="utf-8")


def score(name, answer_dir, output_dir):
    truth = json.loads((Path(answer_dir) / "y.json").read_text(encoding="utf-8"))
    guess = json.loads((Path(output_dir) / "pred.json").read_text(encoding="utf-8"))
    if not isinstance(guess, list) or len(guess) != len(truth):
        sys.exit(f"pred.json 应是长度 {len(truth)} 的数组")
    if name == "intent":
        print(json.dumps({"accuracy": sum(g == t for g, t in zip(guess, truth)) / len(truth)}))
        return
    if not all(isinstance(g, list) and len(g) <= TOP and len(set(g)) == len(g) for g in guess):
        sys.exit(f"每个问题最多给 {TOP} 个不重复的段落编号")
    print(json.dumps({"mrr": sum(1 / (g.index(t) + 1) for g, t in zip(guess, truth) if t in g) / len(truth)}))


{"prepare": prepare, "score": score}[sys.argv[1]](*sys.argv[2:])
