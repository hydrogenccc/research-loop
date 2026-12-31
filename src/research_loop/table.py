"""有一张“题目 + 标准答案”的表，就不用自己写出题、运行和打分的程序。

表是 CSV 或 JSONL，每行一道题，标准答案放在 answer 列。要改的代码里有一个函数，参数名就是表里的列名；
想问模型，再加一个参数 ask。题目按固定的随机顺序分好：一小部分用来找改进，其余封存，只用来复验。
"""

from __future__ import annotations

import csv
import io
import json
import math
import random
import shutil
import sys
from decimal import Decimal, InvalidOperation
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

from research_loop import sandbox
from research_loop.source import module_file, parameters
from research_loop.study import StudyError

LEAST = 100  # 题再少，什么也证实不了
EACH = 10  # 没写 calls 时，平均每道题最多问几次模型
OWN = ("prepare", "run", "score", "metric", "by_item", "screen_seeds", "test_seeds", "lean_seeds")


def read(path):
    """返回 (表里的每一行, 编码)。中文 Excel 存的 CSV 常常是 GBK，不是 UTF-8 时再按 GBK 读，读的是哪种会告诉用户。"""
    path = Path(path)
    try:
        data = path.read_bytes()
        try:
            text, encoding = data.decode("utf-8-sig"), "UTF-8"
        except UnicodeDecodeError:
            text, encoding = data.decode("gb18030"), "GBK"
        file = io.StringIO(text, newline="")
        rows = [json.loads(line) for line in file if line.strip()] if path.suffix == ".jsonl" else list(csv.DictReader(file))
    except (OSError, ValueError, csv.Error) as error:
        raise StudyError(f"题目表读不出来，要用 UTF-8 或 GBK 编码的 CSV 或 JSONL：{error}") from error
    for number, row in enumerate(rows, 1):
        if not isinstance(row, dict) or row.get("answer") in (None, ""):
            has = f"。这一行有的列是 {'、'.join(map(str, row))}" if isinstance(row, dict) else ""
            raise StudyError(f"题目表的第 {number} 道题没有 answer，这一列要写标准答案{has}")
    return rows, encoding


def pick(rows, columns=None):
    """去掉重复的题再打乱。代码看到的内容一样就算同一道题，免得它既用来找改进，又用来复验。"""
    rows = list({json.dumps(_question(row, columns), ensure_ascii=False, sort_keys=True): row for row in rows}.values())
    if len(rows) < LEAST:
        raise StudyError(f"去掉重复的以后只有 {len(rows)} 道题。至少要 {LEAST} 道，不然分不清改进和运气")
    random.Random(20261228).shuffle(rows)
    return rows


def _question(row, columns=None):
    """给代码看的部分。columns 是它能看到的列，不写就是 answer 以外的全部。"""
    return {name: value for name, value in row.items() if (name != "answer" if columns is None else name in columns)}


def _columns(plan, rows, load):
    """返回 (答题函数所在的文件, 代码能看到的列)。

    默认只给起点那一版函数参数里写明的列。表里常有参考答案、人工备注这类列，不拦住的话，AI 把它们加进参数就能抄。
    """
    there = list(dict.fromkeys(name for row in rows for name in row if name not in ("answer", None)))
    module, _, name = plan.get("call", "agent.answer").rpartition(".")
    if not module:
        raise StudyError("call 要写成 文件.函数，例如 agent.answer")
    if (file := module_file(module, load)) is None:
        raise StudyError(f"找不到 {module.replace('.', '/')}.py。答题的函数默认是 agent.py 里的 answer，写在别处就用 call 指明；复验提交时，起点那一版里就要有它")
    if wanted := plan.get("columns"):
        if unknown := [column for column in wanted if column not in there]:
            raise StudyError(f"columns 里的 {'、'.join(unknown)} 不能给代码看，或者表里没有。能写的有 {'、'.join(there)}")
        return file, wanted
    takes = parameters(load(file), name)
    if takes is None or takes[2]:  # 看不出要哪几列，about 会提醒用户
        return file, there
    must, everything, _ = takes
    if "answer" in everything:
        raise StudyError(f"{file} 里的 {name}() 要了 answer，这一列是标准答案，不能给代码看")
    if missing := [one for one in must if one not in (*there, "ask", "embed", "rerank")]:
        raise StudyError(f"{file} 里的 {name}() 要 {'、'.join(missing)}，题目表里没有这一列。参数名要和列名一样，表里有 {'、'.join(there)}")
    if not (columns := [column for column in there if column in everything]):
        raise StudyError(f"{file} 里的 {name}() 没有用到题目表里的列。参数名要和列名一样，表里有 {'、'.join(there)}")
    return file, columns


def sizes(count):
    """怎么分题：开发题几道，之后每批几道、复验几批、精简版几批。"""
    dev = min(100, count // 5)
    batch = max(20, (count - dev) // 16)
    batches = (count - dev) // batch
    return dev, batch, batches - batches // 4, batches // 4


def expand(plan, folder, load):
    """把计划里的 questions 换成出题、运行、打分三条命令。load(文件名) 读出起点那一版的代码。"""
    if extra := [name for name in OWN if name in plan]:
        raise StudyError(f"写了 questions 就不用再写 {'、'.join(extra)}，这些由程序来定")
    table, call, check = Path(plan["questions"]).as_posix(), plan.get("call", "agent.answer"), plan.get("check")
    place = (folder / table).resolve()
    if sys.platform == "darwin" and not any(place.is_relative_to(p) for p in sandbox.PRIVATE):
        raise StudyError("题目表要放在你的用户文件夹里。放在系统文件夹里，没法不让 AI 写的代码看到答案")
    if any(place.is_relative_to((folder / name).resolve()) for name in (*plan["editable"], *plan["readable"])):
        raise StudyError("题目表里有标准答案，不能放进 editable 或 readable。写的是文件夹时，把题目表移到外面")
    rows, _ = read(place)
    entry, columns = _columns(plan, rows, load)
    dev, batch, proof, lean = sizes(len(pick(rows, columns)))
    model = plan.get("model") or {}
    if "name" in model:
        model = {"calls": EACH * max(dev, batch)} | model
    tools = {}  # 除了题目，函数还能要什么
    if "name" in model:
        tools["ask"] = f"ask(提示词, **选项) 问模型，返回回答的文字，temperature 默认是 0；每次运行有 {dev} 道题，一共最多问 {model['calls']} 次。"
    if "embedding" in model:
        tools["embed"] = "embed(文字) 算向量，返回一组小数；给的是一组文字时，返回一组向量。同样的文字只算一次钱，知识库可以每次运行都重新载入。"
    if "rerank" in model:
        tools["rerank"] = "rerank(问题, 一组文字) 给每段文字打分，返回一组小数，顺序和文字一样，越大越相关。"
    about = (f"{entry} 里的 {call.rpartition('.')[2]}() 每次答一道题，参数是 {'、'.join([*columns, *tools])}，返回答案。"
             + ("" if check else "答案要和标准答案一模一样才算对。") + "".join(tools.values()))
    tool = ["{python}", "-m", "research_loop.table"]
    return {"timeout": 60 * math.ceil(max(dev, batch) / 12) if model else 120} | plan | {  # 每次同时答 12 道，问模型的话一轮给一分钟
        "questions": table, "model": model, "context": about + plan.get("context", ""), "metric": "得分" if check else "正确率",
        "by_item": True, "screen_seeds": 1, "test_seeds": proof, "lean_seeds": lean, "shares": [dev, proof * batch, lean * batch],
        "columns": columns, "entry": [entry],
        "prepare": [*tool, "prepare", "{split}", "{seed}", "{input}", "{answer}", table, "{columns}"],
        "run": ["{python}", "{input}/run.py", "{input}", "{output}", call, "{seed}"],
        "score": [*tool, "score", "{answer}", "{output}", *([check] if check else [])]}


def about(plan):
    """开始前告诉用户：题怎么分、大约能认出多大的提升、代码能看到哪些列。"""
    dev, proof, lean = plan["shares"]
    # 按 evaluation/item_sim.py 的模拟，八成把握认出的提升约等于 150 除以题数的平方根；得分带小数时约是 170
    smallest = (170 if plan["check"] else 150) / math.sqrt(proof)
    said = [f"题目表里有 {dev + proof + lean} 道题能用：{dev} 道用来找改进，复验最多 {proof} 道，精简版另用 {lean} 道。"
            f"大约能认出 {smallest:.0f} 个百分点以上的提升。"]
    rows, encoding = read(Path(plan["folder"], plan["questions"]))
    if encoding != "UTF-8":
        said.append(f"题目表不是 UTF-8，按 {encoding} 读的，第一题是 {json.dumps(_question(rows[0]), ensure_ascii=False)[:100]}。看着不对的话，请另存成 UTF-8。")
    columns, hidden = plan["columns"], sorted({name for row in rows for name in row if name not in ("answer", None)} - set(plan["columns"]))
    if hidden:
        said.append(f"代码只看得到 {'、'.join(columns)}。表里的 {'、'.join(hidden)} 不给它看，要给的话在计划里写 columns。")
    elif len(columns) > 1:
        said.append(f"代码看得到 {'、'.join(columns)}。里面要是有参考答案，请在计划里用 columns 写明能看哪几列。")
    return said


def prepare(split, seed, input_dir, answer_dir, path, columns="null"):
    columns = json.loads(columns)
    rows = pick(read(path)[0], columns)
    dev, batch, _, _ = sizes(len(rows))
    start, count = (0, dev) if split == "dev" else (dev + int(seed) * batch, batch)
    rows = rows[start:start + count]
    Path(input_dir, "questions.json").write_text(json.dumps([_question(row, columns) for row in rows], ensure_ascii=False), encoding="utf-8")
    Path(answer_dir, "truth.json").write_text(json.dumps({"split": split, "start": start, "rows": rows, "columns": columns}), encoding="utf-8")
    shutil.copyfile(Path(__file__).with_name("table_run.py"), Path(input_dir, "run.py"))


def score(answer_dir, output_dir, check=None):
    truth = json.loads(Path(answer_dir, "truth.json").read_text(encoding="utf-8"))
    replies = json.loads(Path(output_dir, "answers.json").read_text(encoding="utf-8"))
    judge, points, broken = _judge(check) if check else lambda row, got: same(got, row["answer"]), [], []
    for row, reply in zip(truth["rows"], replies, strict=True):
        try:
            points.append(0.0 if "error" in reply else float(judge(row, reply["answer"])))
        except Exception as error:  # 自己写的 check 对个别答案出错，只算这一道没答对
            points.append(0.0)
            reply["error"] = f"{check} 出错：{type(error).__name__}: {error}"[:300]
            broken.append(reply["error"])
    if len(broken) == len(replies):
        sys.exit(f"{check} 每道题都出错，比如 {broken[0]}")
    out = {"得分" if check else "正确率": sum(points) / len(points), "items": {truth["start"] + i: p for i, p in enumerate(points)}}
    if errors := [reply["error"] for reply in replies if "error" in reply]:
        out["errors"] = {"count": len(errors), "first": errors[0]}
    wrong = [f"{json.dumps(_question(row, truth['columns']), ensure_ascii=False)[:400]}：答 {str(reply.get('error') or reply.get('answer'))[:100]!r}，"
             f"标准答案 {str(row['answer'])[:100]!r}" for row, reply, point in zip(truth["rows"], replies, points) if point < 1]
    if not any(points):  # 多半是写法对不上，给用户看一个例子
        out["sample"] = wrong[0]
    if truth["split"] == "dev":  # 只有开发题的错例能给提想法的模型看
        out["notes"] = f"{len(points)} 道题里 {len(wrong)} 道没答对，例如：\n" + "\n".join(wrong[:10])
    print(json.dumps(out, ensure_ascii=False))


def same(got, want):
    """和标准答案一模一样才算对。有一边是数字时按数值比，所以 3 和 3.0 一样；两边都是文字时，007 和 7 不一样。"""
    if any(isinstance(x, (int, float)) and not isinstance(x, bool) for x in (got, want)):
        try:
            return Decimal(str(got)) == Decimal(str(want))
        except InvalidOperation:
            return False
    return str(got).strip() == str(want).strip()


def _judge(path):
    """用户自己写的打分函数 check(row, got)：row 是表里的一行，got 是函数返回的答案，返回 0 到 1。"""
    spec = spec_from_file_location("check", path)
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.check


if __name__ == "__main__":
    {"prepare": prepare, "score": score}[sys.argv[1]](*sys.argv[2:])
