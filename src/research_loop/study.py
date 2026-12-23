"""替你把一个“A 比 B 好”的想法跑成结论：登记计划、分批跑、检查、写结论、等人确认。

不能一边加种子一边看是否显著，那样没有差别也迟早会“显著”。所以运行前就登记在第几个种子时
查看，看几次就把允许的错误率分成几份，每次的标准都更严。每次运行（包括失败的）都会留下记录。
"""

from __future__ import annotations

import json
import re
import subprocess
import time
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from research_loop.campaign import Artifact, Stage
from research_loop.check import HOLDS, REFUTED, _number, check, parse_claim
from research_loop.check_report import as_dict
from research_loop.record import recorder

WAITING = "等你确认"
DEFAULTS = {"lower_is_better": False, "first_seeds": 5, "max_seeds": 30, "timeout": 600}


class StudyError(ValueError):
    """计划有问题，或当前状态不允许这个操作。"""


def load_plan(path):
    path = Path(path).resolve()
    try:
        plan = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise StudyError(f"{path} 读不出来：{error}") from error
    if not isinstance(plan, dict):
        raise StudyError("计划必须是 JSON 对象")
    unknown = set(plan) - {"question", "claim", "metric", "command", *DEFAULTS}
    if unknown:
        raise StudyError(f"不认识的字段：{'、'.join(sorted(unknown))}")
    plan = DEFAULTS | plan
    for name in ("question", "claim", "metric"):
        if not isinstance(plan.get(name), str) or not plan[name].strip():
            raise StudyError(f"计划缺少 {name}")
    command = plan.get("command")
    if not isinstance(command, list) or not command or not all(isinstance(x, str) for x in command):
        raise StudyError('command 要写成数组，例如 ["python", "train.py", "--method", "{method}", "--seed", "{seed}"]')
    if not all(any(mark in part for part in command) for mark in ("{method}", "{seed}")):
        raise StudyError("command 里要有 {method} 和 {seed}")
    for name, low in (("first_seeds", 3), ("max_seeds", 3), ("timeout", 1)):
        if isinstance(plan[name], bool) or not isinstance(plan[name], int) or plan[name] < low:
            raise StudyError(f"{name} 必须是不小于 {low} 的整数")
    if plan["max_seeds"] < plan["first_seeds"]:
        raise StudyError("max_seeds 不能小于 first_seeds")
    if not isinstance(plan["lower_is_better"], bool):
        raise StudyError("lower_is_better 必须是 true 或 false")
    plan["methods"] = list(_sides(plan["claim"]))
    plan["folder"] = str(path.parent)
    return plan


def _sides(claim):
    match = (re.fullmatch(r"\s*(.+?)\s*>\s*(.+?)\s*", claim)
             or re.fullmatch(r"\s*(.+?)\s*比\s*(.+?)\s*更?好\s*", claim))
    if not match:
        raise StudyError('claim 请写成 "A > B"，表示 A 更好')
    return parse_claim(claim, set(match.groups()))


def execute(plan, method, seed):
    """跑一次。成功时程序最后一行要输出 JSON，里面有指标。失败也返回记录，不抛错。"""
    command = [part.replace("{method}", method).replace("{seed}", str(seed)) for part in plan["command"]]
    started = time.monotonic()
    row = {"method": method, "seed": seed, "status": "failed", plan["metric"]: None}
    try:
        done = subprocess.run(command, cwd=plan["folder"], capture_output=True, text=True,
                              timeout=plan["timeout"])
    except subprocess.TimeoutExpired:
        row |= {"status": "timeout", "error": f"超过 {plan['timeout']} 秒"}
    except OSError as error:
        raise StudyError(f"命令启动不了：{error}") from error
    else:
        lines = done.stdout.strip().splitlines()
        try:
            output = json.loads(lines[-1]) if lines else None
        except json.JSONDecodeError:
            output = None
        value = _number(output.get(plan["metric"])) if isinstance(output, dict) else None
        if done.returncode:
            row["error"] = f"退出码 {done.returncode}：{done.stderr.strip()[-500:]}"
        elif value is None:
            row["error"] = f"最后一行没有输出有效的 {plan['metric']}"
        else:
            row |= {"status": "ok", plan["metric"]: value}
    return row | {"seconds": round(time.monotonic() - started, 3)}


def schedule(plan):
    """在第几个种子时查看：从 first_seeds 开始翻倍，最后一次是 max_seeds。"""
    points, n = [], plan["first_seeds"]
    while n < plan["max_seeds"]:
        points.append(n)
        n *= 2
    return [*points, plan["max_seeds"]]


def judge_runs(plan, rows, looks):
    """用和 research-loop check 完全相同的规则判断。"""
    with TemporaryDirectory() as directory:
        path = Path(directory) / "runs.json"
        path.write_text(json.dumps([{k: v for k, v in r.items() if k != "seconds"} for r in rows]),
                        encoding="utf-8")
        report = check(path, plan["claim"], plan["metric"], plan["lower_is_better"], looks=looks)
    return report


def cannot_continue(plan, rows):
    """继续加种子也没有意义的情况。"""
    for method in plan["methods"]:
        mine = [r for r in rows if r["method"] == method]
        values = [r[plan["metric"]] for r in mine if r["status"] == "ok"]
        if len(values) < 3:
            errors = sorted({r["error"] for r in mine if r["status"] != "ok"})
            return f"{method} 只有 {len(values)} 次成功，先解决运行失败。" + "；".join(errors[:3])
        if len(set(values)) == 1:
            return f"{method} 换了种子结果完全一样，种子可能没有生效"
    return None


# ---------- 写结论 ----------

def facts(plan, report, looked=1):
    """结论里允许出现的数字，全部由程序算出。"""
    item = report.comparisons[0]
    out = {"结论": report.verdict, "原因": item.reason, "更好的方法": plan["methods"][0],
           "对比方法": plan["methods"][1], "指标": plan["metric"],
           "方向": "越低越好" if plan["lower_is_better"] else "越高越好",
           "每个方法的有效种子数": min(item.n_a, item.n_b),
           "计划查看次数": report.looks, "实际查看次数": looked,
           "失败的运行数": sum(r.value is None for r in item.runs)}
    # 平均值只算两边都成功的种子，这样两个平均值相减正好是平均优势。
    seeds = [{r.seed for r in item.runs if r.method == m and r.value is not None} for m in plan["methods"]]
    for method in plan["methods"]:
        values = [r.value for r in item.runs if r.method == method and r.value is not None
                  and (not item.paired or r.seed in seeds[0] & seeds[1])]
        if values:
            out[f"{method} 的平均值"] = sum(values) / len(values)
    if item.diff is not None:
        out |= {"平均优势": item.diff, "置信水平百分数": report.level,
                "区间下限": item.low, "区间上限": item.high}
    return out


def template(known):
    """不用模型时的写法，也是模型写不对时的退路。"""
    a, b, metric = known["更好的方法"], known["对比方法"], known["指标"]
    head = {"成立": f"在 {metric} 上，{a} 优于 {b}。", "不成立": f"结果与预期相反，{a} 没有优于 {b}。"}.get(
        known["结论"], f"现有证据不足以说明 {a} 在 {metric} 上优于 {b}。")
    parts = [head, f"每个方法有 {known['每个方法的有效种子数']} 个种子的有效结果。"]
    if "平均优势" in known:
        parts.append(f"{a} 的平均优势为 {known['平均优势']:.4g}，"
                     f"{known['置信水平百分数']:g}% 区间 [{known['区间下限']:.4g}, {known['区间上限']:.4g}]。")
    if known["失败的运行数"]:
        parts.append(f"另有 {known['失败的运行数']} 次运行失败。")
    return "".join(parts)


def text_problems(answer, known):
    """核对写出来的结论：态度要一致，数字要有出处，失败和证据不足不能省略。"""
    problems, text = [], answer["text"]
    if answer["verdict"] != known["结论"]:
        problems.append(f"检查结果是“{known['结论']}”，不能写成“{answer['verdict']}”")
    if known["结论"] == "证据不足" and not re.search(r"不足|不能|无法|尚不|未能|没有超出", text):
        problems.append("正文没有说明证据不足")
    if known["失败的运行数"] and "失败" not in text:
        problems.append(f"没有写明有 {known['失败的运行数']} 次运行失败")
    for name in (known["更好的方法"], known["对比方法"], known["指标"]):
        text = text.replace(name, " ")
    allowed = [abs(v) for v in known.values() if isinstance(v, (int, float))]
    # “0.77 至 2.63 个百分点”和“[0.77, 2.63]%”里，前一个数字的单位写在后面。
    number = r"\d+(?:\.\d+)?"
    unit = re.compile(rf"(?:\s*(?:至|到|~|～|–|-|,|，)\s*[-+−]?{number})?\s*[\])]?\s*(?:%|个百分点)")
    for found in re.finditer(number, text):
        raw, percent = found.group(), unit.match(text, found.end())
        digits = len(raw.partition(".")[2])
        scales = (1, 100) if percent else (1,)
        if not any(abs(v * k - float(raw)) <= 0.5 * 10 ** -digits + 1e-12 for v in allowed for k in scales):
            problems.append(f"数字 {raw} 在结果里找不到出处")
    return problems


def _answer_shape(value):
    if value.get("verdict") not in ("成立", "证据不足", "不成立"):
        raise ValueError("verdict 只能是 成立、证据不足、不成立")
    if not isinstance(value.get("text"), str) or not value["text"].strip():
        raise ValueError("text 不能为空")


def deepseek_write(plan, known, problems, on_call):
    from research_loop.model import ask

    prompt = ("根据实验检查结果写一段可以放进报告的结论，三到五句，中文。只能使用给出的事实和数字，"
              "可以四舍五入，不要自己计算新数字，不要解释原因，也不要推广到没测过的情况。"
              "返回 JSON：verdict（成立、证据不足或不成立，必须与检查结果一致）和 text。\n"
              f"研究问题：{plan['question']}\n检查结果：{json.dumps(known, ensure_ascii=False)}")
    if problems:
        prompt += "\n上一稿没有通过核对：" + "；".join(problems) + "。请重写。"
    answer = ask(prompt, validate=_answer_shape, on_call=on_call)
    return {"verdict": answer["verdict"], "text": answer["text"].strip()}


def write_conclusion(save, plan, report, looked, write_with=None, max_repairs=2):
    known, problems = facts(plan, report, looked), []
    for attempt in range(1, max_repairs + 2 if write_with else 1):
        calls, started = [], time.monotonic()
        try:
            answer = write_with(plan, known, problems, calls.append)
            problems = text_problems(answer, known)
        except Exception as error:  # 实验已经跑完，写作模型出错不能让结果作废
            answer, problems = None, [f"模型没有写出来：{type(error).__name__}: {error}"]
        save(Stage.ANALYSIS, kind="draft", author="model", attempt=attempt, answer=answer,
             problems=problems, calls=calls, seconds=round(time.monotonic() - started, 3))
        if not problems:
            return answer["text"], "model"
        if answer is None:
            break
    return template(known), "rules"


# ---------- 流程 ----------

def _records(journal, study_id):
    records = journal.list_artifacts(study_id)
    if not records or "plan" not in records[0]["content"]:
        raise StudyError(f"没有找到研究 {study_id}")
    return records


def latest(records):
    return next((r["content"] for r in reversed(records)
                 if r["stage"] == Stage.ANALYSIS and r["content"].get("kind") == "conclusion"), None)


def run(journal, plan=None, study_id=None, write_with=None, tell=lambda text: None):
    """开始一项研究，或接着跑中断的研究。跑过的种子不会重跑，失败的也不会悄悄换掉。"""
    if study_id is None:
        study_id = str(uuid4())
        journal.create_campaign(study_id, plan["question"], datetime.now(UTC).isoformat())
        journal.append_artifact(Artifact.create(study_id, Stage.QUESTION, {"plan": plan}))
    records = _records(journal, study_id)
    plan = records[0]["content"]["plan"]
    if latest(records):
        raise StudyError("这项研究已经有结论了")
    save = recorder(journal, study_id, records[-1]["id"])
    done = {(r["content"]["row"]["method"], r["content"]["row"]["seed"]): r["content"]["row"]
            for r in records if r["stage"] == Stage.EXECUTION}
    looks = {r["content"]["seeds"] for r in records if r["content"].get("kind") == "look"}
    points = schedule(plan)
    if not any(r["stage"] == Stage.EXPERIMENT_SPEC for r in records):
        save(Stage.EXPERIMENT_SPEC, look_at=points, level=round(100 - 5 / len(points), 2))
    rows = []
    for index, point in enumerate(points, 1):
        for seed in range(len(rows) // len(plan["methods"]), point):
            for method in plan["methods"]:
                row = done.get((method, seed))
                if row is None:
                    row = execute(plan, method, seed)
                    save(Stage.EXECUTION, row=row)
                    tell(f"{method} 种子 {seed}：" + (
                        f"{row[plan['metric']]:g}" if row["status"] == "ok" else row["error"]))
                rows.append(row)
        why = cannot_continue(plan, rows)
        if why:
            save(Stage.ANALYSIS, kind="conclusion", status="没有继续", verdict=None, reason=why,
                 text=f"没有得出结论：{why}", author="rules")
            return study_id
        report = judge_runs(plan, rows, len(points))
        item = report.comparisons[0]
        if point not in looks:
            save(Stage.ANALYSIS, kind="look", seeds=point, verdict=report.verdict, reason=item.reason,
                 diff=item.diff, low=item.low, high=item.high, level=report.level)
            tell(f"第 {index} 次查看，每个方法 {point} 个种子：{report.verdict}")
        if report.verdict in (HOLDS, REFUTED):
            break
    text, author = write_conclusion(save, plan, report, index, write_with)
    save(Stage.ANALYSIS, kind="conclusion", status=WAITING, verdict=report.verdict,
         reason=item.reason, text=text, author=author, report=as_dict(report))
    return study_id


def decide(journal, study_id, who, accept, reason):
    """人对结论的决定。每项研究只记一次。"""
    if not who.strip() or not reason.strip():
        raise StudyError("要写明是谁、为什么")
    records = _records(journal, study_id)
    end = latest(records)
    if end is None or end["status"] != WAITING:
        raise StudyError("现在没有等你确认的结论")
    if any(r["stage"] == Stage.DECISION for r in records):
        raise StudyError("已经确认过了")
    recorder(journal, study_id, records[-1]["id"])(
        Stage.DECISION, author="human", who=who.strip(), reason=reason.strip(),
        decision="采用" if accept else "不采用", conclusion=end["text"], verdict=end["verdict"])


def overview(journal, study_id):
    """整理一项研究的计划、每次运行、结论和用量。只读。"""
    records = _records(journal, study_id)
    plan = records[0]["content"]["plan"]
    runs = [r["content"] | {"at": r["created_at"]} for r in records if r["stage"] == Stage.EXECUTION]
    drafts = [r["content"] for r in records if r["content"].get("kind") == "draft"]
    calls = [c for d in drafts for c in d["calls"]]
    end = latest(records)
    decision = next((r["content"] for r in records if r["stage"] == Stage.DECISION), None)
    return {"study": study_id, "plan": plan, "started": records[0]["created_at"],
            "status": decision["decision"] if decision else end["status"] if end else "没有跑完",
            "look_at": schedule(plan),
            "looks": [r["content"] for r in records if r["content"].get("kind") == "look"],
            "runs": runs, "drafts": drafts, "conclusion": end, "decision": decision,
            "failed": sum(r["row"]["status"] != "ok" for r in runs),
            "run_seconds": round(sum(r["row"]["seconds"] for r in runs), 1),
            "model_calls": len(calls),
            "tokens": sum(c["input_tokens"] + c["output_tokens"] for c in calls)}
