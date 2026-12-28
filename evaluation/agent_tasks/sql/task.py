"""出题和打分：BIRD 开发集里 8 个较小的数据库。智能体看不到这个文件，也改不了。

查出来的行和标准答案一样才算对，不看行的先后，和 BIRD 官方的执行准确率一致。
开发题、复验用的题、最后核对用的题互不重叠。
"""

import json
import random
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

RAW = next(p for p in Path(__file__).resolve().parents if (p / "data/eval/raw").is_dir()) / "data/eval/raw"
SIZE = {"dev": 50, "test": 40, "truth": 40}  # 每批几道
START = {"dev": 0, "test": 50, "truth": 730}


def connect(name):
    return sqlite3.connect(f"file:{RAW / 'bird_db' / name}.sqlite?mode=ro", uri=True)


def tables(name):
    with connect(name) as db:
        names = [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")]
        return "\n".join(f"{t}({', '.join(r[1] for r in db.execute(f'PRAGMA table_info(`{t}`)'))})" for t in names)


def questions(rep):
    names = {p.stem for p in (RAW / "bird_db").glob("*.sqlite")}
    found = [q for q in json.loads((RAW / "dev_20240627" / "dev.json").read_text(encoding="utf-8")) if q["db_id"] in names]
    random.Random(20261228 + int(rep)).shuffle(found)
    return found


def prepare(rep, split, seed, input_dir, answer_dir):
    start = START[split] + int(seed) * SIZE[split]
    batch, truth = questions(rep)[start:start + SIZE[split]], []
    for q in batch:
        with connect(q["db_id"]) as db:
            truth.append({"id": q["question_id"], "question": q["question"], "sql": q["SQL"],
                          "rows": db.execute(q["SQL"]).fetchmany(1000)})
    used = sorted({q["db_id"] for q in batch})
    for name in used:  # 苹果的文件系统可以瞬间复制
        source, target = RAW / "bird_db" / f"{name}.sqlite", Path(input_dir, f"{name}.sqlite")
        if subprocess.run(["cp", "-c", source, target], capture_output=True).returncode:
            shutil.copyfile(source, target)
    data = {"tables": {name: tables(name) for name in used},
            "questions": [{"db": q["db_id"], "question": q["question"], "hint": q["evidence"]} for q in batch]}
    Path(input_dir, "data.json").write_text(json.dumps(data), encoding="utf-8")
    Path(answer_dir, "truth.json").write_text(json.dumps({"split": split, "batch": truth}, default=str), encoding="utf-8")


def score(answer_dir, output_dir):
    truth = json.loads(Path(answer_dir, "truth.json").read_text(encoding="utf-8"))
    results = json.loads(Path(output_dir, "answers.json").read_text(encoding="utf-8"))
    right = [r["rows"] is not None and set(map(tuple, r["rows"])) == set(map(tuple, t["rows"]))
             for r, t in zip(results, truth["batch"], strict=True)]
    out = {"accuracy": sum(right) / len(right), "items": {t["id"]: int(ok) for t, ok in zip(truth["batch"], right)}}
    if truth["split"] == "dev":  # 只有开发题的错例给提想法的一方看
        wrong = [f"问题：{t['question']}\n  它写的：{str(r['sql'])[:300]}\n  它查到：{str(r['rows'] if r['rows'] is not None else r['error'])[:120]}"
                 f"\n  正确的：{t['sql'][:300]}\n  应查到：{str(t['rows'])[:120]}"
                 for r, ok, t in zip(results, right, truth["batch"]) if not ok]
        out["notes"] = f"{len(wrong)} 题答错，例如：\n" + "\n".join(wrong[:5])
    print(json.dumps(out, ensure_ascii=False))


{"prepare": prepare, "score": score}[sys.argv[1]](*sys.argv[2:])
