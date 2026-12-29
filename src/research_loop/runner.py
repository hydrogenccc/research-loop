"""跑一次：出题、运行 AI 写的代码、打分。三步分开，只有中间一步是它的代码，关在隔离环境里。"""

from __future__ import annotations

import json
import math
import sys
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

from research_loop import sandbox
from research_loop.check import _number
from research_loop.gate import Answers, Gate
from research_loop.study import StudyError


def _fill(command, **values):
    values["python"] = sys.executable
    out = []
    for part in command:
        for key, value in values.items():
            part = part.replace("{" + key + "}", str(value))
        out.append(part)
    return out


def saved_answers(journal, study_id, most=math.inf):
    """问过的话和花的钱，存在记录旁边。"""
    return Answers(journal.path.with_name(journal.path.stem + "-answers.sqlite3"), study_id, most)


@contextmanager
def _window(plan, split, seed, isolated, answers):
    """计划里写了模型时，给智能体的代码开一个只能问模型的窗口。"""
    if not plan.get("model"):
        yield None
        return
    with TemporaryDirectory() as place:
        unix = Path(place) / "ask" if isolated and sys.platform != "darwin" else None
        with Gate(plan["model"], answers or Answers(), [split, seed], unix) as gate:
            yield gate


def run_once(plan, files, split, seed, isolated=True, answers=None):
    """出题、运行智能体的代码、打分。三步分开，只有中间一步是智能体的代码。"""
    with TemporaryDirectory() as directory, _window(plan, split, seed, isolated, answers) as gate:
        root = Path(directory).resolve()
        at = {name: root / name for name in ("code", "input", "answer", "output", "tmp")}
        for path in at.values():
            path.mkdir()
        folder = Path(plan["folder"])
        code, _, err, _ = sandbox.run(_fill(plan["prepare"], input=at["input"], answer=at["answer"], seed=seed, split=split,
                                            columns=json.dumps(plan.get("columns"))), folder, plan["timeout"], isolated=False)
        if code != 0:
            raise StudyError(f"准备数据失败：{(err or '超时').strip()[-500:]}")
        sandbox.copy_files(folder, at["code"], plan["readable"])
        for name, text in files.items():
            (at["code"] / name).parent.mkdir(parents=True, exist_ok=True)
            (at["code"] / name).write_text(text, encoding="utf-8")
        code, _, err, seconds = sandbox.run(
            _fill(plan["run"], input=at["input"], output=at["output"], seed=seed), at["code"], plan["timeout"],
            readable=(at["input"],), writable=(at["output"], at["code"], at["tmp"]), isolated=isolated, gate=gate)
        row = {"status": "failed", "value": None, "seconds": seconds}
        if gate:
            if gate.trouble:  # 模型服务出了故障，这次不算数。停下来，修好后接着跑
                raise OSError(gate.trouble)
            row |= {"model": gate.used} | {name: count for name, count in (("over", gate.over), ("blank", gate.blank)) if count}
        if code is None:
            return row | {"error": f"超过 {plan['timeout']:g} 秒"}
        refused = f"\n问模型时被拒绝：{gate.refused}" if gate and gate.refused else ""
        if code:
            return row | {"error": f"退出码 {code}：{err.strip()[-800:]}{refused}"}
        # 打分程序看得到答案，所以输出里不能有指向别处的链接。
        if any(p.is_symlink() or (p.is_file() and p.stat().st_nlink > 1) for p in at["output"].rglob("*")):
            return row | {"error": "输出里有链接，不予打分"}
        code, out, err, _ = sandbox.run(_fill(plan["score"], answer=at["answer"], output=at["output"]), folder,
                                        plan["timeout"], isolated=False)
        lines = out.strip().splitlines()
        try:
            result = json.loads(lines[-1]) if lines and code == 0 else None
        except json.JSONDecodeError:
            result = None
        value = _number(result.get(plan["metric"])) if isinstance(result, dict) else None
        if value is None:
            return row | {"error": f"输出无法打分：{(err or out or '没有结果').strip()[-500:]}"}
        if isinstance(result.get("notes"), str):  # 出题人想让提想法的一方看到的话，比如答错的例子
            row["notes"] = result["notes"][:4000]
        if plan.get("questions"):  # 用题目表时，打分程序还会说有几道题出错、一道没答对时答的是什么
            row |= {name: result[name] for name in ("errors", "sample") if name in result}
            if "errors" in row:
                row["errors"]["first"] += refused
        if plan.get("by_item"):
            row["items"] = _items(result.get("items"), value, plan["metric"])
        return row | {"status": "ok", "value": value}


def _items(items, value, metric):
    """每道题的得分，用来按题算证据。"""
    if not isinstance(items, dict) or not items or not all(
            _number(x) is not None and 0 <= _number(x) <= 1 for x in items.values()):
        raise StudyError("计划写了 by_item，打分结果里就要有 items：{题号: 0 到 1 之间的得分}")
    if abs(sum(map(_number, items.values())) / len(items) - value) > 1e-6:
        raise StudyError(f"{metric} 不等于各题得分的平均，不能按题算证据。请去掉 by_item，按种子算")
    return {name: _number(x) for name, x in items.items()}
