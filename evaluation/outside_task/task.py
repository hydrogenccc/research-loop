"""出题和打分，给 evaluation/outside.py 用。对错怎么算，调用论文自己的 eval.py，它不放进本仓库。"""

import csv
import json
import random
import sys
from pathlib import Path
from types import SimpleNamespace


def prepare(split, seed, input_dir, answer_dir, data, batches):
    with Path(data, "train.csv" if split == "dev" else "test.csv").open(encoding="utf-8") as file:
        rows = list(csv.DictReader(file))
    if split == "test":
        random.Random(20261228).shuffle(rows)
        rows = rows[int(seed)::int(batches)]
    Path(input_dir, "transcripts.json").write_text(json.dumps([r["transcript"] for r in rows]), encoding="utf-8")
    Path(answer_dir, "rows.json").write_text(json.dumps(rows), encoding="utf-8")


def score(answer_dir, output_dir, source):
    # eval.py 开头会导入智能体写的 solution。这里没有隔离，所以换成空的，不让它的代码在外面运行。
    sys.modules["solution"] = SimpleNamespace(Solution=None)
    sys.path.insert(0, source)
    card = __import__("eval")
    points = {}
    for row, reply in zip(json.loads(Path(answer_dir, "rows.json").read_text(encoding="utf-8")),
                          json.loads(Path(output_dir, "answers.json").read_text(encoding="utf-8")), strict=True):
        got = card.evaluate_row(row, SimpleNamespace(process=lambda _: reply))
        if got.kind == "abstain":
            points[row["id"]] = float(got.abstain_correct)
        else:
            points[row["id"]] = (got.detection_exact + (got.detection_exact if got.split_accuracy is None else got.split_accuracy)) / 2
    print(json.dumps({"score": sum(points.values()) / len(points), "items": points}))


{"prepare": prepare, "score": score}[sys.argv[1]](*sys.argv[2:])
