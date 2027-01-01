"""读计划、查有没有写错，并锁定考卷：出题和打分用到的每一个文件。"""

from __future__ import annotations

import hashlib
import json
import os
import platform
from dataclasses import dataclass, field
from functools import cache, cached_property, partial
from importlib.metadata import distributions
from pathlib import Path

from research_loop import AuditError, table
from research_loop.commits import History, here
from research_loop.services import check_model, check_tools
from research_loop.source import follow, module_file

FIELDS = {"goal": str, "questions": str, "call": str, "check": str, "metric": str, "editable": list, "readable": list, "columns": list,
          "prepare": list, "run": list, "score": list, "model": dict, "tools": dict, "batches": int, "timeout": int, "workers": int,
          "threads": int, "margin": (int, float)}
LEAST = {"batches": 3, "timeout": 1, "workers": 1, "threads": 1}
COMMANDS = {"prepare": ("{input}", "{answer}", "{batch}"), "run": ("{input}", "{output}"), "score": ("{answer}", "{output}")}


@dataclass(frozen=True)
class Plan:
    """一份查过的计划。文件名都相对于 folder。"""

    folder: Path
    file: str  # 计划自己的文件名
    goal: str
    editable: tuple[str, ...]  # 允许 AI 改的文件或文件夹
    prepare: tuple[str, ...]  # 出题、运行、打分三条命令。写了 questions 就由 table.py 来填
    run: tuple[str, ...]
    score: tuple[str, ...]
    metric: str
    batches: int  # 题分成几批
    entry: tuple[str, ...]  # 运行时最先用到的文件，从它开始找代码还引用了什么
    exam: dict[str, str]  # 出题和打分用到的文件，和内容的指纹
    sealed: tuple[str, ...]  # 其中不能给代码看的：命令里直接写的，比如题目表和打分程序
    given: dict[str, str]  # 代码能看、不能改的文件（readable），和内容的指纹
    size: int = 0  # 一共多少道题，用题目表时才知道
    questions: str = ""
    call: str = "agent.answer"
    check: str = ""
    columns: tuple[str, ...] = ()
    model: dict = field(default_factory=dict)
    tools: dict = field(default_factory=dict)
    margin: float = 0.03  # 退回到前面的版本，最多允许差多少
    timeout: int = 120
    workers: int = 4  # 同时跑几版代码
    threads: int = 1  # 每次运行同时答几道题，用题目表时有用

    @cached_property
    def rules(self):
        """怎么考：除了被检查的代码和题目，计划里还有什么会影响得分。"""
        model = {name: value for name, value in self.model.items() if name not in ("budget", "prices")}
        return digest_of(self.run, self.score, self.exam, self.given, model, self.tools)

    @cached_property
    def setting(self):
        """怎么考，加上在什么环境里考。都一样，以前跑过的结果才能接着用。"""
        return digest_of(environment(), self.rules)

    def check_unchanged(self):
        """跑到一半，考卷被改过就停下：前后用的不是同一张卷子，不能比较。"""
        for name, before in (self.exam | self.given).items():
            path = self.folder / name
            if not path.is_file() or digest(path.read_bytes()) != before:
                raise AuditError(f"{name} 在开始后被改过或删掉了，前后的结果不能比较。请再跑一次")


def load(path, span):
    """读计划，返回 (计划, 这串提交的历史)。

    span 是要检查的提交。代码能看到题目表的哪些列，按改动之前那一版的函数来定；editable 里可以写提交里才新建的文件。
    """
    path = Path(path).resolve()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as error:
        raise AuditError(f"找不到计划文件 {path}") from error
    except json.JSONDecodeError as error:
        raise AuditError(f"{path.name} 第 {error.lineno} 行附近写得不对，看看是不是多了或少了逗号、引号、括号（{error.msg}）") from error
    except (OSError, UnicodeDecodeError) as error:
        raise AuditError(f"{path} 读不出来：{error}") from error
    if not isinstance(raw, dict):
        raise AuditError("计划必须是 JSON 对象")
    if unknown := set(raw) - set(FIELDS):
        raise AuditError(f"不认识的字段：{'、'.join(sorted(unknown))}。能写的有 {'、'.join(FIELDS)}")
    for name, value in raw.items():
        if not isinstance(value, FIELDS[name]) or isinstance(value, bool):
            raise AuditError(f"计划里的 {name} 写得不对，要写成{_kind(FIELDS[name])}")
        if FIELDS[name] is list and not all(isinstance(x, str) for x in value):
            raise AuditError(f"{name} 要写成文字数组")
        if value < LEAST[name] if name in LEAST else name == "margin" and not 0 < value < 1:
            raise AuditError(f"{name} 要不小于 {LEAST[name]}" if name in LEAST else "margin 要在 0 和 1 之间，0.03 表示最多差 3 个百分点")
    if not raw.get("editable"):
        raise AuditError("editable 里至少要有一个允许修改的文件")
    folder = path.parent
    history = History(folder, span)
    read = history.reader(history.start)
    raw |= {"editable": [Path(_inside(folder, name)).as_posix() for name in raw["editable"]], "readable": _files(folder, raw.get("readable", []))}
    check_model(raw.get("model", {}))
    check_tools(raw.get("tools", {}), raw.get("model", {}))
    if raw.get("questions"):
        raw = table.expand(raw, folder, read)
    if not raw.get("goal", "").strip():
        raise AuditError("计划缺少 goal，用一句话写明这些改动想让什么变好")
    for name, marks in COMMANDS.items():
        if not raw.get(name):
            raise AuditError(f"计划里要么写 questions（题目表），要么写 prepare、run、score 三条命令，现在缺少 {name}")
        if missing := [mark for mark in marks if not any(mark in part for part in raw[name])]:
            raise AuditError(f"{name} 里缺少 {'、'.join(missing)}")
    if "batches" not in raw:
        raise AuditError("自己写出题命令时，要用 batches 写明题一共分几批")
    if "name" in raw.get("model", {}) and "calls" not in raw["model"]:
        raise AuditError("自己写运行命令时，model 里要写 calls：一版代码答一批题，最多问几次模型")
    if any("{answer}" in part for part in raw["run"]):
        raise AuditError("run 里不能有 {answer}，被检查的代码不应该知道答案在哪")
    exam = _exam_files(folder, [raw["prepare"], raw["score"]])
    sealed = [name for name in exam if name in (*raw["prepare"], *raw["score"])]
    if not sealed:
        raise AuditError("prepare 和 score 里要写明计划文件夹里的脚本")
    if open_ := [name for name in sealed if any(name == place or name.startswith(place + "/") for place in raw["editable"])]:
        raise AuditError(f"{'、'.join(open_)} 负责出题或打分，不能让 AI 修改")
    if "entry" not in raw:
        modules = [module for flag, module in zip(raw["run"], raw["run"][1:]) if flag == "-m"]
        raw["entry"] = [part for part in raw["run"] if part.endswith(".py") and read(part) is not None] + [
            file for name in modules if (file := module_file(f"{name}.__main__", read) or module_file(name, read))]
    given = {name: digest((folder / name).read_bytes()) for name in raw.pop("readable")}
    lists = {name: tuple(value) for name, value in raw.items() if isinstance(value, list)}
    return Plan(folder=folder, file=path.name, given=given, sealed=tuple(sealed),
                exam={name: digest((folder / name).read_bytes()) for name in exam}, **{"metric": "正确率"} | raw | lists), history


def _exam_files(folder, commands):
    """出题和打分用到的文件：命令里写的，加上这些程序引用到的本地模块。只看命令的话，改掉被引用的那个，分数照样会变。"""
    named = [part for command in commands for part in command if os.path.isfile(folder / part)]
    return sorted({*named, *follow([name for name in named if name.endswith(".py")], partial(here, folder))})


def _inside(folder, name):
    path = (folder / name).resolve()
    if path == folder:
        raise AuditError("editable 和 readable 里不能写整个文件夹。写明文件或子文件夹就行，代码引用到的其他模块会自动带上")
    if not path.is_relative_to(folder):
        raise AuditError(f"找不到 {name}，它必须在计划所在的文件夹里")
    return path.relative_to(folder)


def _files(folder, names):
    """这些文件的名字。写成文件夹时，里面的文件都算，隐藏的除外。"""
    found = []
    for name in names:
        path = folder / _inside(folder, name)
        if path.is_dir():
            places = [file.relative_to(folder) for file in sorted(path.rglob("*")) if file.is_file()]
            found += [p.as_posix() for p in places if not any(part.startswith(".") or part == "__pycache__" for part in p.parts)]
        elif path.is_file():
            found.append(path.relative_to(folder).as_posix())
        else:
            raise AuditError(f"找不到 {name}，它必须在计划所在的文件夹里")
    return list(dict.fromkeys(found))


def _kind(kind):
    return {str: "文字", list: "文字数组", dict: "对象", int: "整数"}.get(kind, "数字")


@cache
def environment():
    """Python 的版本和装了哪些库。库升级以后，以前跑的结果就不能接着用了。"""
    return digest_of(platform.python_version(), sorted({f"{one.name}=={one.version}" for one in distributions()}))


def digest(data):
    return hashlib.sha256(data).hexdigest()


def digest_of(*parts):
    return digest(json.dumps(parts, ensure_ascii=False, sort_keys=True).encode())


def code_id(files):
    return digest_of(files)[:16]
