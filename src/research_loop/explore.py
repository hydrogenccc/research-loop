"""主线：让智能体反复改代码找改进，或者拿 Git 里已有的提交，交出来的结论都经得起复验。

探索时放手：每个想法快速比一下，更好就先留下，接着往上叠（search.py）。
汇报时从严：换没见过的题（prove.py）或没用过的种子（prove_seeds.py），先看整体，再逐个标明哪些改动真有用。
模型只提想法和改代码（propose.py）；跑什么、留不留、何时停都由程序决定。
已经有一串提交、不需要再找想法时，用 audit 从 Git 历史里取出每一版（commits.py），直接复验。
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from research_loop import sandbox
from research_loop.campaign import Artifact, Stage
from research_loop.commits import apply
from research_loop.lab import CONFIRM_START, ERROR_RATE, KEPT, Lab
from research_loop.plan import check_model, code_id, digest, with_modules
from research_loop.propose import agent_propose, deepseek_propose
from research_loop.prove import lean, prove, report
from research_loop.prove_seeds import confirm, finish
from research_loop.search import search
from research_loop.study import StudyError, schedule
from research_loop.view import all_records, conclusion_of


def explore(journal, plan=None, files=None, study_id=None, propose=None, isolated=True, tell=lambda text: None,
            commits=None, untangle=False, budget=None):
    """开始或接着跑一次探索，返回编号。propose 不填时，按计划用 agent 命令或 DeepSeek。

    给了 commits（见 read_commits）就不再找想法，直接把这些提交逐个复验。这时默认不把代码发给模型；
    untangle 表示提交缠在一起、程序拆不开时，可以让模型来拆。budget 临时换掉计划里的花费上限。
    """
    if study_id is None:
        _check_isolation(isolated)
        if not commits:
            given, plan = plan["readable"], with_modules(plan, files)
            if more := [name for name in plan["readable"] if name not in given]:
                tell(f"代码还引用了 {'、'.join(more)}，会一起带上，AI 改不了。想让它也能改，就写进 editable。")
        study_id = str(uuid4())
        journal.create_campaign(study_id, plan["goal"], datetime.now(UTC).isoformat())
        journal.append_artifact(Artifact.create(study_id, Stage.QUESTION,
                                                {"explore": plan, "files": files, "isolated": isolated}
                                                | ({"commits": commits, "untangle": untangle} if commits else {})))
    records = all_records(journal, study_id)
    start = records[0]["content"]
    plan, original = start["explore"], start["files"]
    if conclusion_of(records):
        raise StudyError("这次探索已经结束了")
    if budget is not None:
        plan = plan | {"model": plan["model"] | {"budget": budget}}
        check_model(plan["model"])
    _check_isolation(start["isolated"])
    propose = propose or (agent_propose if plan.get("agent") else deepseek_propose)
    for name, before in plan["locked"].items():
        file = Path(plan["folder"]) / name
        if not file.is_file() or digest(file.read_bytes()) != before:
            raise StudyError(f"{name} 在开始后被改过或删掉了，结果前后不能比较。请新开一次探索")
    lab = Lab(plan, journal, study_id, records, start["isolated"], tell)
    lab.opened = _opened_before(journal, study_id, plan, start.get("commits"))
    lab.once(Stage.EXPERIMENT_SPEC, "spec", lambda: {
        "look_at": "每批都看" if plan.get("by_item") else schedule(plan), "error_rate": ERROR_RATE,
        "test": "封存到最后，分批打开，只用来复验" if plan.get("by_item") else "封存到最后，只运行一次"})
    if start.get("commits"):
        _check_start(lab, original)
        chain = _replay(lab, original, start["commits"])
    else:
        chain = search(lab, original, propose)
    if plan.get("by_item") and len(chain) > 1:
        prove(lab, chain)
        lean(lab, chain, None if start.get("commits") and not start.get("untangle") else propose)
        end = lambda: report(lab, chain)
    else:
        proof = confirm(lab, chain) if len(chain) > 1 else None
        end = lambda: finish(lab, chain, proof)
    lab.once(Stage.ANALYSIS, "conclusion", end)
    return study_id


def _check_start(lab, files):
    """起点那一版先单独跑一批：它跑不起来，后面的比较都没有意义。这一批本来就要跑，不多花时间和钱。"""
    split, seed = ("test", 0) if lab.plan["by_item"] else ("dev", CONFIRM_START)
    lab.check_first(lab.values((files,), split, [seed])[1][0][0], "起点那一版")


def _replay(lab, original, commits):
    """把 Git 里的提交当成已经留下的改动，记进记录。"""
    chain = [original]
    for index, commit in enumerate(commits):
        files = apply(chain[-1], commit["files"])
        lab.once(Stage.HYPOTHESES, f"idea-{index}-1", lambda: {
            "kind": "idea", "index": index, "attempt": 1, "idea": commit["title"], "commit": commit["id"],
            "files": commit["files"], "error": None, "base": code_id(chain[-1]), "calls": [], "seconds": 0})
        lab.once(Stage.ANALYSIS, f"verdict-{index}", lambda: {
            "kind": "verdict", "index": index, "outcome": KEPT, "code": code_id(files), "screen": None, "error": None})
        chain.append(files)
    return chain


def _opened_before(journal, study_id, plan, commits):
    """同样的出题方式，测试集在别的探索里开过几次。看得越多，越可能碰巧通过。

    同样的提交、同样多的题重新复验不算，结果还是那一个。看完再加题就要算，因为题数应该事先定好。
    """
    count = 0
    for item in journal.list_campaigns():
        records = journal.list_artifacts(item["id"]) if item["id"] != study_id else []
        first = records[0]["content"] if records else {}
        other = first.get("explore")
        if commits and first.get("commits") == commits and other["test_seeds"] == plan["test_seeds"]:
            continue
        if other and _exam(other) == _exam(plan):  # 一次都没跑通的不算看过
            count += any(r["content"].get("split") == "test" and r["content"]["row"]["status"] == "ok" for r in records)
    return count


def _exam(plan):
    """出题的命令，和它用到的文件的内容。这些都一样，出的就是同样的题。"""
    return plan["folder"], plan["prepare"], {part: plan["locked"][part] for part in plan["prepare"] if part in plan["locked"]}


def _check_isolation(isolated):
    if isolated and not sandbox.available():
        raise StudyError("这台电脑没有可用的隔离环境，不能直接运行模型写的代码。macOS 自带；Linux 请安装 bubblewrap，并允许普通用户使用")
