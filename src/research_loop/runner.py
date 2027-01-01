"""出一批题，让一版代码来答，再打分。三步分开，只有中间一步是被检查的代码，关在隔离环境里。"""

from __future__ import annotations

import json
import re
import sys
from contextlib import contextmanager
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from tempfile import TemporaryDirectory

from research_loop import AuditError, sandbox
from research_loop.gate import Gate
from research_loop.plan import digest, digest_of
from research_loop.store import Purse, Store


@dataclass(frozen=True)
class Paper:
    """一批题。题目和答案分开放，每一版代码用的都是这一份。"""

    batch: int
    input: Path
    answer: Path

    @cached_property
    def asked(self):
        """题目的指纹。"""
        return _mark(self.input)

    @cached_property
    def mark(self):
        """题目和答案的指纹。出题程序读了哪些文件不用管，出来的东西一样，就是同一批题。"""
        return digest_of(self.asked, _mark(self.answer))


def prepare(plan, batch, place):
    """出第 batch 批题，放在 place 文件夹里。"""
    paper = Paper(batch, place / "input", place / "answer")
    for folder in (paper.input, paper.answer):
        folder.mkdir(parents=True)
    code, _, err, _ = sandbox.run(_fill(plan.prepare, input=paper.input, answer=paper.answer, batch=batch, columns=json.dumps(plan.columns)),
                                  plan.folder, plan.timeout, isolated=False)
    if code != 0:
        raise AuditError(f"出题的程序出错了：{(err or f'超过 {plan.timeout} 秒').strip()[-500:]}")
    return paper


def run_once(plan, files, paper, isolated=True, store=None, purse=None):
    """一版代码答一批题，返回一条记录：status 是 ok 时，items 是每道题的得分；是 failed 时，error 是报错。

    代码自己的错写在记录里。计划写错了、模型服务出故障，都和代码无关，直接抛出来。
    """
    store = store or Store()
    with TemporaryDirectory() as place, _window(plan, paper.batch, isolated, store, purse or Purse(store)) as gate:
        at = {name: Path(place).resolve() / name for name in ("code", "output", "tmp")}
        for path in at.values():
            path.mkdir()
        sandbox.copy_files(plan.folder, at["code"], plan.given)
        for name, text in files.items():
            (at["code"] / name).parent.mkdir(parents=True, exist_ok=True)
            (at["code"] / name).write_text(text, encoding="utf-8")
        code, _, err, seconds = sandbox.run(
            _fill(plan.run, input=paper.input, output=at["output"], batch=paper.batch), at["code"], plan.timeout,
            readable=(paper.input,), writable=(at["output"], at["code"], at["tmp"]), isolated=isolated, gate=gate)
        row = {"status": "failed", "seconds": seconds}
        if gate:
            if gate.trouble:  # 这次不算数。停下来，修好后接着跑
                raise OSError(gate.trouble)
            row |= {"model": gate.used} | {name: count for name, count in (("over", gate.over), ("blank", gate.blank)) if count}
        if code is None:
            return row | {"error": f"超过 {plan.timeout} 秒"}
        refused = f"\n问模型时被拒绝：{gate.refused}" if gate and gate.refused else ""
        if code:
            return row | {"error": f"退出码 {code}：{err.strip()[-800:]}{refused}"}
        # 打分程序看得到答案，所以输出里不能有指向别处的链接
        if any(p.is_symlink() or (p.is_file() and p.stat().st_nlink > 1) for p in at["output"].rglob("*")):
            return row | {"error": "输出里有链接，不予打分"}
        code, out, err, _ = sandbox.run(_fill(plan.score, answer=paper.answer, output=at["output"]), plan.folder, plan.timeout, isolated=False)
        lines = out.strip().splitlines()
        try:
            result = json.loads(lines[-1]) if lines and code == 0 else None
        except json.JSONDecodeError:
            result = None
        if not isinstance(result, dict):
            return row | {"error": f"输出无法打分：{(err or out or '没有结果').strip()[-500:]}"}
        row |= {name: result[name] for name in ("errors", "sample") if name in result}  # 用题目表时，还会说有几道题出错、答成了什么样
        if "errors" in row:
            row["errors"]["first"] += refused
        return row | {"status": "ok"} | _points(result, plan.metric)


def _points(result, metric):
    """每道题的得分，和它们的平均。"""
    items = result.get("items")
    if not isinstance(items, dict) or not items or not all(type(x) in (int, float) and 0 <= x <= 1 for x in items.values()):
        raise AuditError('打分程序最后一行要输出 {"items": {题号: 得分}}，得分在 0 到 1 之间')
    value = sum(items.values()) / len(items)
    if type(result.get(metric)) in (int, float) and abs(result[metric] - value) > 1e-6:
        raise AuditError(f"打分程序给的 {metric} 不等于各题得分的平均，这种指标不能一道题一道题地比")
    return {"value": value, "items": items}


@contextmanager
def _window(plan, batch, isolated, store, purse):
    """代码要问模型、用外部工具时，给它开一个小窗口。都用不着就不开。"""
    if not plan.model and not plan.tools:
        yield None
        return
    with TemporaryDirectory() as place:
        unix = Path(place) / "ask" if isolated and sys.platform != "darwin" else None
        with Gate(plan.model, plan.tools, store, purse, batch, unix) as gate:
            yield gate


def _fill(command, **values):
    values["python"] = sys.executable
    return [re.sub(r"\{(\w+)\}", lambda found: str(values.get(found[1], found[0])), part) for part in command]


def _mark(folder):
    return digest_of([[path.relative_to(folder).as_posix(), digest(path.read_bytes())] for path in sorted(folder.rglob("*")) if path.is_file()])
