"""有一张“题目 + 标准答案”的表，就不用自己写出题、运行和打分的程序。

表是 CSV 或 JSONL，每行一道题，标准答案放在 answer 列。要改的代码里有一个函数，参数名就是表里的列名；
想问模型，再加一个参数 ask。题目按固定的随机顺序分好：一小部分用来找改进，其余封存，只用来复验。
"""

from __future__ import annotations

import csv
import json
import math
import random
import shutil
import sys
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

from research_loop import sandbox
from research_loop.study import StudyError

LEAST = 100  # 题再少，什么也证实不了
OWN = ("prepare", "run", "score", "metric", "by_item", "screen_seeds", "test_seeds", "lean_seeds")


def load(path):
    """返回去重、打乱后的题。题目相同的只留一道，免得它既用来找改进，又用来复验。"""
    path = Path(path)
    try:
        with path.open(encoding="utf-8-sig", newline="") as file:
            rows = [json.loads(line) for line in file if line.strip()] if path.suffix == ".jsonl" else list(csv.DictReader(file))
    except (OSError, ValueError, csv.Error) as error:
        raise StudyError(f"题目表读不出来，要用 UTF-8 编码的 CSV 或 JSONL：{error}") from error
    for number, row in enumerate(rows, 1):
        if not isinstance(row, dict) or row.get("answer") in (None, ""):
            raise StudyError(f"题目表的第 {number} 道题没有 answer，这一列要写标准答案")
    rows = list({json.dumps(_question(row), ensure_ascii=False, sort_keys=True): row for row in rows}.values())
    if len(rows) < LEAST:
        raise StudyError(f"去掉重复的以后只有 {len(rows)} 道题。至少要 {LEAST} 道，不然分不清改进和运气")
    random.Random(20261228).shuffle(rows)
    return rows


def _question(row):
    return {name: value for name, value in row.items() if name != "answer"}


def sizes(count):
    """怎么分题：开发题几道，之后每批几道、复验几批、精简版几批。"""
    dev = min(100, count // 5)
    batch = max(20, (count - dev) // 16)
    batches = (count - dev) // batch
    return dev, batch, batches - batches // 4, batches // 4


def expand(plan, folder):
    """把计划里的 questions 换成出题、运行、打分三条命令。"""
    if extra := [name for name in OWN if name in plan]:
        raise StudyError(f"写了 questions 就不用再写 {'、'.join(extra)}，这些由程序来定")
    table, call, check = Path(plan["questions"]).as_posix(), plan.get("call", "agent.answer"), plan.get("check")
    place = (folder / table).resolve()
    if sys.platform == "darwin" and not any(place.is_relative_to(p) for p in sandbox.PRIVATE):
        raise StudyError("题目表要放在你的用户文件夹里。放在系统文件夹里，没法不让 AI 写的代码看到答案")
    if any(place.is_relative_to((folder / name).resolve()) for name in (*plan.get("editable", ()), *plan.get("readable", ()))):
        raise StudyError("题目表里有标准答案，不能放进 editable 或 readable")
    rows = load(place)
    dev, batch, proof, lean = sizes(len(rows))
    model = {"calls": 3 * max(dev, batch)} | plan["model"] if plan.get("model") else {}
    file, _, name = call.rpartition(".")
    about = (f"{file.replace('.', '/')}.py 里的 {name}() 每次答一道题，参数是 {'、'.join([*_question(rows[0]), *(['ask'] if model else [])])}，返回答案。"
             + ("" if check else "答案要和标准答案一模一样才算对。")
             + (f"ask(提示词, **选项) 问模型，返回回答的文字，temperature 默认是 0；每次运行有 {dev} 道题，一共最多问 {model['calls']} 次。" if model else ""))
    tool = ["{python}", "-m", "research_loop.table"]
    return plan | {
        "questions": table, "model": model, "context": about + plan.get("context", ""), "metric": "得分" if check else "正确率",
        "by_item": True, "screen_seeds": 1, "test_seeds": proof, "lean_seeds": lean, "shares": [dev, proof * batch, lean * batch],
        "prepare": [*tool, "prepare", "{split}", "{seed}", "{input}", "{answer}", table],
        "run": ["{python}", "{input}/run.py", "{input}", "{output}", call, "{seed}"],
        "score": [*tool, "score", "{answer}", "{output}", *([check] if check else [])]}


def about(plan):
    """开始前告诉用户题怎么分、大约能认出多大的提升。"""
    dev, proof, lean = plan["shares"]
    # 按 evaluation/item_sim.py 的模拟，八成把握认出的提升约等于 150 除以题数的平方根；得分带小数时没有最后一次检验，约是 186
    return (f"题目表里有 {dev + proof + lean} 道题能用：{dev} 道用来找改进，复验最多 {proof} 道，精简版另用 {lean} 道。"
            f"大约能认出 {(186 if plan["check"] else 150) / math.sqrt(proof):.0f} 个百分点以上的提升。")


def prepare(split, seed, input_dir, answer_dir, path):
    rows = load(path)
    dev, batch, _, _ = sizes(len(rows))
    start, count = (0, dev) if split == "dev" else (dev + int(seed) * batch, batch)
    rows = rows[start:start + count]
    Path(input_dir, "questions.json").write_text(json.dumps([_question(row) for row in rows], ensure_ascii=False), encoding="utf-8")
    Path(answer_dir, "truth.json").write_text(json.dumps({"split": split, "start": start, "rows": rows}), encoding="utf-8")
    shutil.copyfile(Path(__file__).with_name("table_run.py"), Path(input_dir, "run.py"))


def score(answer_dir, output_dir, check=None):
    truth = json.loads(Path(answer_dir, "truth.json").read_text(encoding="utf-8"))
    replies = json.loads(Path(output_dir, "answers.json").read_text(encoding="utf-8"))
    judge = _judge(check) if check else lambda row, got: str(got).strip() == str(row["answer"]).strip()
    pairs = list(zip(truth["rows"], replies, strict=True))
    points = [0.0 if "error" in reply else float(judge(row, reply["answer"])) for row, reply in pairs]
    out = {"得分" if check else "正确率": sum(points) / len(points), "items": {truth["start"] + i: p for i, p in enumerate(points)}}
    if truth["split"] == "dev":  # 只有开发题的错例能给提想法的模型看
        wrong = [f"{json.dumps(_question(row), ensure_ascii=False)[:400]}：答 {str(reply.get('error') or reply.get('answer'))[:100]!r}，"
                 f"标准答案 {str(row['answer'])[:100]!r}" for (row, reply), point in zip(pairs, points) if point < 1]
        out["notes"] = f"{len(pairs)} 道题里 {len(wrong)} 道没答对，例如：\n" + "\n".join(wrong[:10])
    print(json.dumps(out, ensure_ascii=False))


def _judge(path):
    """用户自己写的打分函数 check(row, got)：row 是表里的一行，got 是函数返回的答案，返回 0 到 1。"""
    spec = spec_from_file_location("check", path)
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.check


if __name__ == "__main__":
    {"prepare": prepare, "score": score}[sys.argv[1]](*sys.argv[2:])
