"""对照训练日志和结果表，找出跑过但没有写进结果表的运行。

每个日志文件算一次运行。方法名和种子先从文件路径里认，认不出再看文件开头。
认不出的只计数，不猜。
"""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path

SUFFIXES = (".log", ".txt", ".out")
HEAD = 200_000
SEED = re.compile(r"(?<![a-z])seed[\"']?\s*[-_=: ]?\s*[\"']?(\d+)", re.I)


def _named(text, methods, prefix=""):
    """返回文字里出现的方法名；new 和 new_v2 都能匹配时取更长的。"""
    for method in sorted(methods, key=len, reverse=True):
        if re.search(rf"{prefix}(?<![A-Za-z0-9]){re.escape(method)}(?![A-Za-z0-9])", text, re.I):
            return method
    return None


def _seed_key(seed):
    try:
        return str(int(float(seed)))
    except (TypeError, ValueError, OverflowError):
        return str(seed)


def scan(root, methods):
    """返回 ({(方法, 种子): [文件]}, 认不出的文件)。"""
    root = Path(root)
    found, unknown = {}, []
    for path in sorted(p for p in root.rglob("*") if p.is_file() and p.suffix in SUFFIXES):
        name = str(path.relative_to(root))
        with path.open(encoding="utf-8", errors="replace") as stream:
            head = stream.read(HEAD)
        method = (_named(name, methods)
                  or _named(head, methods, r"\b(?:method|model|algo\w*|variant)\b\W{1,4}"))
        seed = SEED.search(name) or SEED.search(head)
        if method and seed:
            found.setdefault((method, _seed_key(seed.group(1))), []).append(name)
        else:
            unknown.append(name)
    return found, unknown


def compare_logs(root, runs, methods, targets):
    """返回 (需要处理的问题, 说明)。methods 用来认名字，只对 targets 里的方法报问题。"""
    found, unknown = scan(root, methods)
    if not found:
        return ["在日志里没有认出任何一次运行。文件名或开头需要写明方法名和 seed，例如 new_seed3.log。"], []
    recorded = Counter((r.method, _seed_key(r.seed)) for r in runs)
    problems, notes = [], []
    for method in targets:
        logged = {seed: files for (name, seed), files in found.items() if name == method}
        missing = {s: f for s, f in logged.items() if not recorded[method, s]}
        if missing:
            files = [name for group in missing.values() for name in group]
            problems.append(f"{method} 有 {len(files)} 次运行有日志、但不在结果表里：种子 "
                            + "、".join(sorted(missing, key=lambda s: (len(s), s)))
                            + f"（{'、'.join(files[:5])}{' 等' if len(files) > 5 else ''}）。请补进结果表，或说明为什么排除。")
        again = [s for s, f in logged.items() if recorded[method, s] and len(f) > recorded[method, s]]
        if again:
            problems.append(f"{method} 的种子 {'、'.join(sorted(again, key=lambda s: (len(s), s)))} "
                            "日志份数比结果表里的记录多，可能重跑后只留了一次。")
        silent = sum(1 for (name, seed) in recorded if name == method and seed not in logged)
        if silent:
            notes.append(f"{method} 有 {silent} 个种子在结果表里、但没有找到日志")
    if unknown:
        notes.append(f"有 {len(unknown)} 个日志认不出方法或种子，没有参与对照："
                     + "、".join(unknown[:5]) + (" 等" if len(unknown) > 5 else ""))
    return problems, notes
