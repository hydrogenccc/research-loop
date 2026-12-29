"""读计划、查有没有写错，并把出题和打分的文件锁定。"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from research_loop import table
from research_loop.check import _number
from research_loop.study import StudyError

DEFAULTS = {"lower_is_better": False, "context": "", "readable": [], "agent": [], "prove_each": True, "ideas": 12,
            "screen_seeds": 3, "first_seeds": 8, "max_seeds": 32, "test_seeds": 12, "timeout": 120, "workers": 4,
            "model": {}, "by_item": False, "lean_seeds": 6, "questions": "", "call": "agent.answer", "check": ""}
COMMANDS = {"prepare": ("{input}", "{answer}", "{seed}", "{split}"), "run": ("{input}", "{output}", "{seed}"),
            "score": ("{answer}", "{output}")}


def _inside(folder, name):
    path = (folder / name).resolve()
    if not path.is_relative_to(folder) or not path.is_file():
        raise StudyError(f"找不到 {name}，它必须在计划所在的文件夹里")
    return path


def _editable(folder, names):
    """允许修改的文件现在的内容。写成文件夹时，里面的文本文件都算。"""
    found = {}
    for name in names:
        path = (folder / name).resolve()
        inside = sorted(path.rglob("*")) if path.is_dir() and path != folder and path.is_relative_to(folder) else [_inside(folder, name)]
        for file in inside:
            place = file.relative_to(folder)
            if file.is_file() and not any(part.startswith(".") or part == "__pycache__" for part in place.parts):
                try:
                    found[place.as_posix()] = file.read_text(encoding="utf-8")
                except UnicodeDecodeError as error:
                    raise StudyError(f"{place} 不是文本文件，不能放在 editable 里") from error
    return found


def load_plan(path):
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
    folder = path.parent
    if plan.get("questions"):
        plan = table.expand(plan, folder)
    plan = DEFAULTS | plan
    for name in ("goal", "metric"):
        if not isinstance(plan.get(name), str) or not plan[name].strip():
            raise StudyError(f"计划缺少 {name}")
    if not isinstance(plan["context"], str):
        raise StudyError("context 必须是文字")
    for name in ("lower_is_better", "prove_each", "by_item"):
        if not isinstance(plan[name], bool):
            raise StudyError(f"{name} 必须是 true 或 false")
    for name in ("editable", "readable", "agent"):
        if not isinstance(plan[name], list) or not all(isinstance(x, str) for x in plan[name]):
            raise StudyError(f"{name} 要写成文字数组")
    if not plan["editable"]:
        raise StudyError("editable 里至少要有一个允许修改的文件")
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
    plan["editable"] = [Path(name).as_posix() for name in plan["editable"]]
    files = _editable(folder, plan["editable"])
    overlap = locked & set(files)
    if overlap:
        raise StudyError(f"{'、'.join(sorted(overlap))} 负责出题或打分，不能让智能体修改")
    if not locked:
        raise StudyError("prepare 和 score 里要写明计划文件夹里的脚本")
    for name in plan["readable"]:
        _inside(folder, name)
    plan["locked"] = {name: digest((folder / name).read_bytes()) for name in sorted(locked | set(plan["readable"]))}
    plan["folder"] = str(folder)
    return plan, files


def check_model(model):
    """智能体要问的模型：name 和 calls（每次运行最多问几次）必填。"""
    known = {"name": str, "calls": int, "url": str, "key": str, "options": dict, "prices": dict, "budget": (int, float)}
    if not isinstance(model, dict) or set(model) - set(known):
        raise StudyError(f"model 要写成对象，字段只能是 {'、'.join(known)}")
    if model and not {"name", "calls"} <= set(model):
        raise StudyError("model 里要有 name（模型名）和 calls（每次运行最多问几次）")
    for name, value in model.items():
        if not isinstance(value, known[name]) or isinstance(value, bool) or not value:
            raise StudyError(f"model 里的 {name} 写得不对")
    prices = model.get("prices", {})
    if prices and (set(prices) != {"input", "cached", "output"} or any(_number(p) is None for p in prices.values())):
        raise StudyError("prices 要写明 input、cached、output，单位是每百万 token 的价格")
    if "budget" in model and (not prices or model["budget"] < 0):
        raise StudyError("budget（最多花多少钱）要大于 0，还要写明 prices，不然算不出花了多少")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def code_id(files):
    return digest(json.dumps(files, sort_keys=True).encode())[:12]
