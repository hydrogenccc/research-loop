"""读计划、查有没有写错，并把出题和打分的文件锁定。"""

from __future__ import annotations

import hashlib
import json
from functools import partial
from pathlib import Path

from research_loop import table
from research_loop.check import _number
from research_loop.commits import History, here
from research_loop.gate import DEEPSEEK, RANKS, VECTORS, services
from research_loop.source import follow, module_file
from research_loop.study import StudyError

DEFAULTS = {"lower_is_better": False, "context": "", "readable": [], "agent": [], "prove_each": True, "ideas": 12,
            "screen_seeds": 3, "first_seeds": 8, "max_seeds": 32, "test_seeds": 12, "timeout": 120, "workers": 4,
            "model": {}, "by_item": False, "lean_seeds": 6, "questions": "", "call": "agent.answer", "check": "", "columns": []}
COMMANDS = {"prepare": ("{input}", "{answer}", "{seed}", "{split}"), "run": ("{input}", "{output}", "{seed}"),
            "score": ("{answer}", "{output}")}


def load_plan(path, span=None):
    """读计划，返回 (计划, AI 可以改的文件现在的内容)。

    span 是要复验的提交，这时按起点那一版的函数来定代码能看到题目表的哪些列；editable 里也可以写提交里才新建的文件。
    """
    path = Path(path).resolve()
    try:
        plan = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise StudyError(f"{path} 读不出来：{error}") from error
    if not isinstance(plan, dict):
        raise StudyError("计划必须是 JSON 对象")
    unknown = set(plan) - {"goal", "metric", "editable", *COMMANDS, *DEFAULTS}
    if unknown:
        raise StudyError(f"不认识的字段：{'、'.join(sorted(unknown))}")
    for name in ("editable", "readable", "agent", "columns"):
        if not isinstance(plan.get(name, []), list) or not all(isinstance(x, str) for x in plan.get(name, [])):
            raise StudyError(f"{name} 要写成文字数组")
    for name in ("context", "questions", "call", "check"):
        if not isinstance(plan.get(name, ""), str):
            raise StudyError(f"{name} 必须是文字")
    if not isinstance(plan.get("model", {}), dict):
        raise StudyError('model 要写成对象，例如 {"name": "deepseek-flash"}')
    if not plan.get("editable"):
        raise StudyError("editable 里至少要有一个允许修改的文件")
    folder, history = path.parent, History(str(path.parent), span) if span else None
    read = history.reader(history.start) if history else partial(here, folder)
    files = {name: _text(folder, name) for name in _inside(folder, plan["editable"], must=not span)}
    plan |= {"editable": [Path(name).as_posix() for name in plan["editable"]], "readable": _inside(folder, plan.get("readable", []))}
    if plan.get("questions"):
        plan = table.expand(plan, folder, read)
    plan = DEFAULTS | plan
    for name in ("goal", "metric"):
        if not isinstance(plan.get(name), str) or not plan[name].strip():
            raise StudyError(f"计划缺少 {name}")
    for name in ("lower_is_better", "prove_each", "by_item"):
        if not isinstance(plan[name], bool):
            raise StudyError(f"{name} 必须是 true 或 false")
    for name, marks in COMMANDS.items():
        command = plan.get(name)
        if not isinstance(command, list) or not command or not all(isinstance(x, str) for x in command):
            raise StudyError(f"{name} 要写成命令数组")
        missing = [m for m in marks if not any(m in part for part in command)]
        if missing:
            raise StudyError(f"{name} 里缺少 {'、'.join(missing)}")
    if any("{answer}" in part for part in plan["run"]):
        raise StudyError("run 里不能有 {answer}，智能体的代码不应该知道答案在哪")
    check_model(plan["model"])
    for name, low in (("ideas", 1), ("screen_seeds", 1 if plan["by_item"] else 2), ("first_seeds", 3), ("max_seeds", 3),
                      ("test_seeds", 3), ("lean_seeds", 0), ("timeout", 1), ("workers", 1)):
        if isinstance(plan[name], bool) or not isinstance(plan[name], int) or plan[name] < low:
            raise StudyError(f"{name} 必须是不小于 {low} 的整数")
    if plan["max_seeds"] < plan["first_seeds"] or plan["max_seeds"] > 10_000:
        raise StudyError("max_seeds 不能小于 first_seeds，也不能超过 10000")
    # 打分和准备数据的文件锁定：中途被改过就停下，不能换了题目接着跑。
    locked = {part for name in ("prepare", "score") for part in plan[name] if (folder / part).is_file()}
    overlap = locked & set(files)
    if overlap:
        raise StudyError(f"{'、'.join(sorted(overlap))} 负责出题或打分，不能让智能体修改")
    if not locked:
        raise StudyError("prepare 和 score 里要写明计划文件夹里的脚本")
    plan["locked"] = {name: digest((folder / name).read_bytes()) for name in sorted(locked | set(plan["readable"]))}
    plan["folder"] = str(folder)
    if not plan["questions"]:  # 运行时最先用到的文件，从它开始找代码还引用了什么
        first = [part for part in plan["run"] if part.endswith(".py") and read(part) is not None]
        modules = [module for flag, module in zip(plan["run"], plan["run"][1:]) if flag == "-m"]
        plan["entry"] = first + [file for m in modules if (file := module_file(f"{m}.__main__", read) or module_file(m, read))]
    return plan, files


def _inside(folder, names, must=True):
    """这些文件的名字。写成文件夹时，里面的文件都算，隐藏的除外。"""
    found = []
    for name in names:
        path = (folder / name).resolve()
        if path == folder:
            raise StudyError("editable 和 readable 里不能写整个文件夹。写明文件或子文件夹就行，代码引用到的其他模块会自动带上")
        if path.is_relative_to(folder) and path.is_dir():
            places = [file.relative_to(folder) for file in sorted(path.rglob("*")) if file.is_file()]
            found += [p.as_posix() for p in places if not any(part.startswith(".") or part == "__pycache__" for part in p.parts)]
        elif path.is_relative_to(folder) and path.is_file():
            found.append(path.relative_to(folder).as_posix())
        elif must:
            raise StudyError(f"找不到 {name}，它必须在计划所在的文件夹里")
    return list(dict.fromkeys(found))


def _text(folder, name):
    try:
        return (folder / name).read_text(encoding="utf-8")
    except UnicodeDecodeError as error:
        raise StudyError(f"{name} 不是文本文件，不能放在 editable 里") from error


def with_modules(plan, files):
    """AI 可以改的代码还引用了别的本地模块时一起带上，不然跑不起来。AI 改不了它们，和 readable 一样锁定。"""
    fixed = plan["locked"].keys() - set(plan["readable"])
    found = follow([*files, *plan["entry"], *plan["readable"]],
                   lambda name: files.get(name) or (None if name in fixed else here(plan["folder"], name)))
    more = sorted(found.keys() - files.keys() - set(plan["readable"]))
    return plan | {"readable": [*plan["readable"], *more],
                   "locked": plan["locked"] | {name: digest(Path(plan["folder"], name).read_bytes()) for name in more}}


def check_model(model):
    """智能体要问的模型。对话模型要写 name 和 calls（每次运行最多问几次），向量模型写在 embedding 里，重排模型写在 rerank 里，用到哪种写哪种。"""
    known = {"name": str, "calls": int, "url": str, "key": str, "options": dict, "prices": dict, "budget": (int, float), "embedding": dict, "rerank": dict}
    _fields(model, known, "model")
    if model and not {"name", "embedding", "rerank"} & set(model) or ("name" in model) != ("calls" in model):
        raise StudyError("model 里要有 name（模型名）和 calls（每次运行最多问几次）；不问对话模型的话，只写 embedding 或 rerank")
    prices = model.get("prices", {})
    if prices and (set(prices) != {"input", "cached", "output"} or any(_number(p) is None for p in prices.values())):
        raise StudyError("prices 要写明 input、cached、output，单位是每百万 token 的价格")
    for kind, path, what in (("embedding", VECTORS, "向量"), ("rerank", RANKS, "重排")):
        if kind not in model:
            continue
        _fields(model[kind], {"name": str, "url": str, "key": str, "options": dict, "price": (int, float)}, kind)
        if "name" not in model[kind]:
            raise StudyError(f"{kind} 里要有 name（{what}模型的名字）")
        if services(model)[path].get("url", DEEPSEEK).startswith(DEEPSEEK):
            raise StudyError(f"{kind} 里要写 url（{what}服务的地址，到 {path} 前面为止）和 key（密钥的变量名）。默认的 DeepSeek 没有{what}接口")
        if "budget" in model and "price" not in model[kind]:
            raise StudyError(f"写了 budget，{kind} 里就要写 price（每百万 token 的价格），不收费就写 0")
    if "budget" in model:
        if model["budget"] <= 0 or "name" in model and not prices:
            raise StudyError("budget（最多花多少钱）要大于 0，还要写明 prices，不然算不出花了多少")


def _fields(given, known, where):
    if not isinstance(given, dict) or set(given) - set(known):
        raise StudyError(f"{where} 要写成对象，字段只能是 {'、'.join(known)}")
    for name, value in given.items():
        if (not isinstance(value, known[name]) or isinstance(value, bool) or not value and name != "price"
                or isinstance(value, (int, float)) and value < 0):
            raise StudyError(f"{where} 里的 {name} 写得不对")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def code_id(files):
    return digest(json.dumps(files, sort_keys=True).encode())[:12]
