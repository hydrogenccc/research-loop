"""只看代码的写法，不运行它：用到哪些本地模块、提到哪些文件、函数要哪几个参数。"""

from __future__ import annotations

import ast
import re
from functools import lru_cache
from pathlib import PurePosixPath as Place

ROOTS = (Place("."), Place("src"))  # 从这两处找本地模块，table_run.py 运行时也是


def follow(starts, read):
    """从 starts 开始，跟着 import 把用到的本地模块都找出来，返回 {文件名: 内容}。read(文件名) 返回内容，没有就返回 None。"""
    found, seen, todo = {}, set(), list(starts)
    while todo:
        name = todo.pop()
        if name in seen:
            continue
        seen.add(name)
        if (text := read(name)) is not None:
            found[name] = text
            todo += _imports(name, text) if name.endswith(".py") else []
    return found


def module_file(module, read):
    """模块写在哪个文件里，没有就返回 None。找的次序和 Python 一样。"""
    stems = [root / module.replace(".", "/") for root in ROOTS]
    return next((file for stem in stems for file in (f"{stem}/__init__.py", f"{stem}.py") if read(file) is not None), None)


def _files(places, parts):
    """模块名可能对应的文件，包括它外层的包。可能的都列出来，有没有要看过才知道。"""
    return [f"{place.joinpath(*parts[:n])}{end}" for place in places for n in range(1, len(parts) + 1) for end in (".py", "/__init__.py")]


def _imports(name, text):
    here = Place(name).parent
    out = [str(folder / "__init__.py") for folder in (here, *here.parents)]
    for node in ast.walk(_parse(text)):
        if isinstance(node, ast.Import):
            out += [file for alias in node.names for file in _files((*ROOTS, here), alias.name.split("."))]
        elif isinstance(node, ast.ImportFrom):
            places = (here, *here.parents)[node.level - 1:node.level] if node.level else (*ROOTS, here)
            base = node.module.split(".") if node.module else []
            out += [file for alias in node.names for file in _files(places, [*base, alias.name])]
    return out


def mentioned(files):
    """代码里的文字提到的文件名和文件夹名。比如 open("prompts/a.txt") 提到了 prompts 和 a.txt。"""
    return {part for name, text in files.items() if name.endswith(".py") for node in ast.walk(_parse(text))
            if isinstance(node, ast.Constant) and isinstance(node.value, str) for part in re.split(r"[/\\]", node.value)} - {"", ".", ".."}


def parameters(text, function):
    """函数的参数：(必须给的, 全部, 有没有 **)。不是在这个文件里用 def 写的，就看不出来，返回 None。"""
    found = [node for node in _parse(text).body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == function]
    if not found:
        return None
    a = found[-1].args
    plain, only = [x.arg for x in (*a.posonlyargs, *a.args)], [x.arg for x in a.kwonlyargs]
    must = plain[:len(plain) - len(a.defaults)] + [name for name, default in zip(only, a.kw_defaults) if default is None]
    return must, plain + only, a.kwarg is not None


@lru_cache(256)
def _parse(text):
    try:
        return ast.parse(text)
    except (SyntaxError, ValueError):  # 写坏了的代码，运行时自然会报错
        return ast.Module([], [])
