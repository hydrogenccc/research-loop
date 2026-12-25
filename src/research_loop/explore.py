"""让智能体反复改代码找改进，交出来的结论经得起复验。

探索时放手：每个想法用固定的几个种子快速比一下，更好就先留下，接着往上叠。
汇报时从严：换一批没用过的种子，先证实“整体确实更好”，再逐个标明哪些改动单独得到证实。
测试集封存到最后只开一次。模型只提想法和改代码；跑什么、留不留、何时停都由程序决定。
"""

from __future__ import annotations

import difflib
import hashlib
import json
import math
import re
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, datetime
from pathlib import Path
from statistics import mean
from tempfile import TemporaryDirectory
from uuid import uuid4

from research_loop import sandbox, study
from research_loop.campaign import Artifact, Stage
from research_loop.check import _number, interval, t_quantile
from research_loop.record import recorder
from research_loop.study import WAITING, StudyError, schedule

ERROR_RATE = 0.05  # 证实的结论里，出现任何一个假改进的概率上限
CONFIRM_START = 10_000  # 复验种子从这里开始，不和探索时用过的重复
TEST_START = 90_000_000
HEADROOM = 0.7  # 探索时新代码只能用时限的七成，免得留下的改动到复验时才超时，连累其他改动
HOPE = 0.5  # 复验时的乐观程度，见 _hopeless
KEPT, DROPPED = "先留下", "没有更好"
BROKEN, REPEATED, NO_ANSWER = "运行失败", "和试过的一样", "没有给出可用的改动"
DEFAULTS = {"lower_is_better": False, "context": "", "readable": [], "agent": [], "prove_each": True, "ideas": 12,
            "screen_seeds": 3, "first_seeds": 8, "max_seeds": 32, "test_seeds": 12, "timeout": 120, "workers": 4}
COMMANDS = {"prepare": ("{input}", "{answer}", "{seed}", "{split}"), "run": ("{input}", "{output}", "{seed}"),
            "score": ("{answer}", "{output}")}


# ---------- 计划 ----------

def _inside(folder, name):
    path = (folder / name).resolve()
    if not path.is_relative_to(folder) or not path.is_file():
        raise StudyError(f"找不到 {name}，它必须在计划所在的文件夹里")
    return path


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
    plan = DEFAULTS | plan
    folder = path.parent
    for name in ("goal", "metric"):
        if not isinstance(plan.get(name), str) or not plan[name].strip():
            raise StudyError(f"计划缺少 {name}")
    if not isinstance(plan["context"], str):
        raise StudyError("context 必须是文字")
    for name in ("lower_is_better", "prove_each"):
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
    for name, low in (("ideas", 1), ("screen_seeds", 2), ("first_seeds", 3), ("max_seeds", 3),
                      ("test_seeds", 3), ("timeout", 1), ("workers", 1)):
        if isinstance(plan[name], bool) or not isinstance(plan[name], int) or plan[name] < low:
            raise StudyError(f"{name} 必须是不小于 {low} 的整数")
    if plan["max_seeds"] < plan["first_seeds"] or plan["max_seeds"] > 10_000:
        raise StudyError("max_seeds 不能小于 first_seeds，也不能超过 10000")
    # 打分和准备数据的文件锁定：中途被改过就停下，不能换了题目接着跑。
    locked = {part for name in ("prepare", "score") for part in plan[name] if (folder / part).is_file()}
    overlap = locked & set(plan["editable"])
    if overlap:
        raise StudyError(f"{'、'.join(sorted(overlap))} 负责出题或打分，不能让智能体修改")
    if not locked:
        raise StudyError("prepare 和 score 里要写明计划文件夹里的脚本")
    plan["locked"] = {name: _digest(_inside(folder, name).read_bytes())
                      for name in sorted(locked | set(plan["readable"]))}
    plan["folder"] = str(folder)
    return plan, {name: _inside(folder, name).read_text(encoding="utf-8") for name in plan["editable"]}


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def code_id(files):
    return _digest(json.dumps(files, sort_keys=True).encode())[:12]


# ---------- 跑一次 ----------

def _fill(command, **values):
    values["python"] = sys.executable
    out = []
    for part in command:
        for key, value in values.items():
            part = part.replace("{" + key + "}", str(value))
        out.append(part)
    return out


def run_once(plan, files, split, seed, isolated=True):
    """出题、运行智能体的代码、打分。三步分开，只有中间一步是智能体的代码。"""
    with TemporaryDirectory() as directory:
        root = Path(directory).resolve()
        at = {name: root / name for name in ("code", "input", "answer", "output", "tmp")}
        for path in at.values():
            path.mkdir()
        folder = Path(plan["folder"])
        code, _, err, _ = sandbox.run(_fill(plan["prepare"], input=at["input"], answer=at["answer"], seed=seed,
                                            split=split), folder, plan["timeout"], isolated=False)
        if code != 0:
            raise StudyError(f"准备数据失败：{(err or '超时').strip()[-500:]}")
        sandbox.copy_files(folder, at["code"], plan["readable"])
        for name, text in files.items():
            (at["code"] / name).parent.mkdir(parents=True, exist_ok=True)
            (at["code"] / name).write_text(text, encoding="utf-8")
        code, _, err, seconds = sandbox.run(
            _fill(plan["run"], input=at["input"], output=at["output"], seed=seed), at["code"], plan["timeout"],
            readable=(at["input"],), writable=(at["output"], at["tmp"]), isolated=isolated)
        row = {"status": "failed", "value": None, "seconds": seconds}
        if code is None:
            return row | {"error": f"超过 {plan['timeout']:g} 秒"}
        if code:
            return row | {"error": f"退出码 {code}：{err.strip()[-800:]}"}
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
        return row | {"status": "ok", "value": value}


# ---------- 提想法 ----------

def check_proposal(answer, editable):
    if not isinstance(answer.get("idea"), str) or not answer["idea"].strip():
        raise ValueError("缺少 idea")
    files = answer.get("files")
    if not isinstance(files, dict) or not files or not all(isinstance(v, str) and v.strip() for v in files.values()):
        raise ValueError("files 要写成 {文件名: 完整内容}")
    outside = set(files) - set(editable)
    if outside:
        raise ValueError(f"不能修改 {'、'.join(sorted(outside))}")
    for name, text in files.items():
        if name.endswith(".py"):
            try:
                compile(text, name, "exec")
            except (SyntaxError, ValueError) as error:
                raise ValueError(f"{name} 有语法错误：{error}") from error


def _prompt(plan, files, history, broken, in_folder=False):
    """broken 是上一稿的 {idea, files, error}；没有就提新想法。in_folder 表示代码已经放在智能体眼前，让它直接改。"""
    better = "越低越好" if plan["lower_is_better"] else "越高越好"
    answer = (
        f"当前文件夹里的 {'、'.join(files)} 就是现在的代码，请直接修改。新建的文件不会保留；数据不在这里，不用试着运行。\n"
        "改完后，最后一行只输出 JSON，字段 idea 用一句中文写明改了什么、为什么。"
        "只有没法改文件时，才在这个 JSON 里加上 files（对象，键是文件名，值是修改后的完整文件内容）。\n"
        if in_folder else
        "返回 JSON：idea（一句中文，写明改了什么、为什么）和 files（对象，键是文件名，值是修改后的完整文件内容）。\n"
        f"当前代码：{json.dumps(files, ensure_ascii=False)}\n")
    prompt = (
        f"你在改进一段机器学习代码。目标：{plan['goal']}\n指标 {plan['metric']}，{better}。\n{plan['context']}\n"
        "每次只做一个改动，说清为什么可能有效。代码在隔离环境里运行，不能联网，只能用已有的库，"
        f"单次不能超过 {plan['timeout'] * HEADROOM:g} 秒，只用一个线程。必须保留现有的命令行参数和输出格式。\n"
        f"{answer}试过的想法和结果：{json.dumps(history, ensure_ascii=False)}\n")
    if broken:
        draft = "文件夹里已经是上一稿的代码。" if in_folder else f"上一稿代码：{json.dumps(broken['files'], ensure_ascii=False)}\n"
        prompt += f"上一稿“{broken['idea']}”运行失败：{broken['error']}\n{draft}请修好它，不要换想法。"
    else:
        prompt += "请提出一个没试过的新改动。"
    return prompt


def deepseek_propose(plan, files, history, broken, on_call):
    from research_loop.model import ask

    answer = ask(_prompt(plan, files, history, broken), validate=lambda a: check_proposal(a, plan["editable"]),
                 max_tokens=8000, on_call=on_call, temperature=1.0)
    return {"idea": answer["idea"].strip(), "files": answer["files"]}


def agent_propose(plan, files, history, broken, on_call):
    """用计划里 agent 写的命令提想法。它在只放着当前代码的临时文件夹里运行，直接改文件，最后说一句改了什么。

    它要联网、要用自己的配置，所以以用户的权限运行，只是看不到题目所在的文件夹和 Git 历史。
    """
    prompt, problem = _prompt(plan, files, history, broken, in_folder=True), ""
    draft = files | (broken["files"] if broken else {})
    for _ in range(3):
        started, outcome = time.monotonic(), "ok"
        try:
            with TemporaryDirectory() as directory:
                work, note = Path(directory).resolve() / "code", Path(directory).resolve() / "prompt.txt"
                for name, text in draft.items():
                    (work / name).parent.mkdir(parents=True, exist_ok=True)
                    (work / name).write_text(text, encoding="utf-8")
                note.write_text(prompt + problem, encoding="utf-8")
                command = [part.replace("{prompt}", str(note)) for part in plan["agent"]]
                if sandbox.available():
                    command = sandbox.hide(command, _secrets(Path(plan["folder"])))
                done = subprocess.run(command, input=prompt + problem, cwd=work, capture_output=True, text=True,
                                      timeout=900)
                if done.returncode:
                    raise OSError(f"{plan['agent'][0]} 退出码 {done.returncode}：{(done.stderr or done.stdout).strip()[-500:]}")
                answer = _last_json(done.stdout)
                # 不跟着链接读，免得把藏起来的文件带进下一次的要求里。
                now = {name: (work / name).read_text(encoding="utf-8") for name in files
                       if (work / name).is_file() and not (work / name).is_symlink()}
                changed = {name: text for name, text in now.items() if text != files[name]}
                # 文件改了就以文件为准：回答里再附的代码可能被按屏幕宽度折行，已经坏了。
                answer["files"] = changed or answer.get("files")
                if not answer["files"]:
                    raise ValueError(f"{'、'.join(files)} 没有任何改动")
            check_proposal(answer, plan["editable"])
            return {"idea": answer["idea"].replace("\n", "").strip(), "files": answer["files"]}
        except subprocess.TimeoutExpired as error:
            outcome = "超时"
            raise OSError(f"{plan['agent'][0]} 超过 900 秒没有回答") from error
        except ValueError as error:
            outcome = f"未通过校验：{error}"
            problem = f"\n上次的结果未通过校验：{error}。请重新做一次。"
            said = done.stdout.strip()[-400:]
        except OSError as error:
            outcome = f"运行失败：{error}"
            raise
        finally:
            on_call({"model": plan["agent"][0], "outcome": outcome, "seconds": round(time.monotonic() - started, 3),
                     "input_tokens": 0, "output_tokens": 0})
    raise ValueError(f"智能体最后的输出：{said}\n{outcome}")  # 接新的智能体时，靠这段看出它哪里没按要求做


def _secrets(folder):
    """题目、答案和打分程序所在的文件夹，以及能翻出它们的 Git 历史。"""
    git = subprocess.run(["git", "-C", str(folder), "rev-parse", "--path-format=absolute", "--git-common-dir"],
                         capture_output=True, text=True) if shutil.which("git") else None
    return [folder, *([Path(git.stdout.strip())] if git and git.returncode == 0 else [])]


def _last_json(text):
    """智能体常在 JSON 前后说几句话，取最后一个含 idea 的对象。有的会按屏幕宽度折行，所以允许字符串里有换行。"""
    found, decoder, at = None, json.JSONDecoder(strict=False), 0
    while match := re.compile(r"\{").search(text, at):
        try:
            value, at = decoder.raw_decode(text, match.start())
            if "idea" in value:
                found = value
        except json.JSONDecodeError:
            at = match.end()
    if found is None:
        raise ValueError("没有找到含 idea 的 JSON")
    return found


# ---------- 判断 ----------

def strictness(looks, tests):
    """把允许的错误率平分给每个比较和每次查看，返回 interval() 用的倍数。"""
    return 0.025 / (ERROR_RATE / tests / looks)


def _hopeless(diff, margin, seeds, most, looks):
    """真实差距就算比目前看到的大一些（HOPE 倍标准误），跑满种子也证实不了。"""
    def quantile(n):
        return t_quantile(1 - 0.025 / looks, n - 1)
    error = margin / quantile(seeds)
    return diff + HOPE * error < quantile(most) * error * math.sqrt(seeds / most)


class Lab:
    """带记录的实验室：同一份代码、同一个种子只跑一次，中断后从记录里接着用。"""

    def __init__(self, plan, journal, study_id, records, isolated=True, tell=lambda text: None):
        self.plan, self.isolated, self.tell = plan, isolated, tell
        self.save = recorder(journal, study_id, records[-1]["id"])
        self.original = code_id(records[0]["content"]["files"]) if "files" in records[0]["content"] else None
        self.done, self.kept = {}, {}
        for r in records:
            c = r["content"]
            if r["stage"] == Stage.EXECUTION:
                self.done[c["code"], c["split"], c["seed"]] = c["row"]
            elif "key" in c:
                self.kept[c["key"]] = c

    def once(self, stage, key, make):
        """某一步只做一次。已有记录就直接用，保证续跑走同一条路。"""
        if key not in self.kept:
            content = make() | {"key": key}
            self.save(stage, **content)
            self.kept[key] = content
        return self.kept[key]

    def values(self, versions, split, seeds):
        """并行跑几份代码在几个种子上的结果。返回每份代码的结果列表，已按方向换算成越大越好。"""
        seeds = list(seeds)
        jobs = {(code_id(files), split, seed): files for files in versions for seed in seeds}
        todo = {key: files for key, files in jobs.items() if key not in self.done}
        with ThreadPoolExecutor(min(self.plan["workers"], len(todo) or 1)) as pool:
            running = {pool.submit(run_once, self._limits(key), files, split, key[2], self.isolated): key
                       for key, files in todo.items()}
            try:
                for future in as_completed(running):
                    code, _, seed = key = running[future]
                    self.done[key] = row = future.result()
                    self.save(Stage.EXECUTION, code=code, split=split, seed=seed, row=row)
            except BaseException:
                pool.shutdown(cancel_futures=True)
                raise
        sign = -1 if self.plan["lower_is_better"] else 1
        rows = [[self.done[code_id(files), split, seed] for seed in seeds] for files in versions]
        return [[None if r["value"] is None else sign * r["value"] for r in line] for line in rows], rows

    def _limits(self, key):
        code, split, seed = key
        if split != "dev" or seed >= CONFIRM_START or code == self.original:
            return self.plan
        return self.plan | {"timeout": self.plan["timeout"] * HEADROOM}

    def compare(self, new, old, seeds, looks):
        """逐次查看，返回 (是否更好, 每次查看的结果, 失败原因)。"""
        points, seen = schedule(self.plan), []
        for point in points:
            (a, b), rows = self.values((new, old), "dev", seeds[:point])
            error = next((r["error"] for r in rows[0] + rows[1] if r["status"] != "ok"), None)
            if error:
                return False, seen, error
            diff, low, high = interval(a, b, True, looks)
            seen.append({"seeds": point, "diff": diff, "low": low, "high": high, "level": round(100 - 5 / looks, 3)})
            if low > 0:
                return True, seen, None
            if diff <= 0 or _hopeless(diff, high - diff, point, points[-1], looks):
                break  # 提前放弃只会少报，不会增加假改进
        return False, seen, None


# ---------- 流程 ----------

def explore(journal, plan=None, files=None, study_id=None, propose=None, isolated=True, tell=lambda text: None):
    """开始或接着跑一次探索，返回编号。propose 不填时，按计划用 agent 命令或 DeepSeek。"""
    if study_id is None:
        _check_isolation(isolated)
        study_id = str(uuid4())
        journal.create_campaign(study_id, plan["goal"], datetime.now(UTC).isoformat())
        journal.append_artifact(Artifact.create(study_id, Stage.QUESTION,
                                                {"explore": plan, "files": files, "isolated": isolated}))
    records = _records(journal, study_id)
    start = records[0]["content"]
    plan, original = start["explore"], start["files"]
    if _conclusion(records):
        raise StudyError("这次探索已经结束了")
    _check_isolation(start["isolated"])
    propose = propose or (agent_propose if plan.get("agent") else deepseek_propose)
    for name, digest in plan["locked"].items():
        if _digest(_inside(Path(plan["folder"]), name).read_bytes()) != digest:
            raise StudyError(f"{name} 在探索开始后被改过，结果前后不能比较。请新开一次探索")
    lab = Lab(plan, journal, study_id, records, start["isolated"], tell)
    lab.opened = _opened_before(journal, study_id, plan)
    looks, screen = schedule(plan), range(plan["screen_seeds"])
    lab.once(Stage.EXPERIMENT_SPEC, "spec", lambda: {
        "look_at": looks, "error_rate": ERROR_RATE,
        "test": "封存到最后，只运行一次"})
    (base,), rows = lab.values((original,), "dev", screen)
    error = next((r["error"] for r in rows[0] if r["status"] != "ok"), None)
    if error:
        raise StudyError(f"原来的代码就跑不通，请先修好：{error}")
    tell(f"原来的代码：{plan['metric']} {_shown(plan, mean(base)):.4g}")

    chain, tried, history = [original], {code_id(original)}, []
    for index in range(plan["ideas"]):
        verdict, idea, used = _try(lab, propose, index, chain[-1], tried, history)
        history.append({"想法": idea["idea"], "结果": verdict["outcome"],
                        **({"平均变化": round(verdict["screen"], 5)} if verdict["screen"] is not None else {}),
                        **({"错误": verdict["error"][-200:]} if verdict["error"] else {})})
        if verdict["outcome"] == KEPT:
            chain.append(used)
        tell(f"{index + 1}. {idea['idea'][:60]}：{verdict['outcome']}")
    proof = _confirm(lab, chain, looks) if len(chain) > 1 else None
    lab.once(Stage.ANALYSIS, "conclusion", lambda: _finish(lab, chain, proof))
    return study_id


def _check_isolation(isolated):
    if isolated and not sandbox.available():
        raise StudyError("这台电脑没有可用的隔离环境，不能直接运行模型写的代码。macOS 自带；Linux 请安装 bubblewrap，并允许普通用户使用")


def _shown(plan, value):
    return -value if plan["lower_is_better"] else value


def _try(lab, propose, index, best, tried, history):
    """处理一个想法，返回 (判定, 提案, 完整代码)。跑不起来时让模型修一次。"""
    plan, broken = lab.plan, None
    for attempt in (1, 2):
        def ask():
            calls, started, error = [], time.monotonic(), None
            try:
                answer = propose(plan, best, history, broken, calls.append)
                check_proposal(answer, plan["editable"])
            except ValueError as problem:  # 格式一直不对只算这个想法作废，断网等故障要停下
                if plan.get("agent") and index == 0:  # 多半是没登录、没设密钥，别等到早上才发现一整晚都跑空了
                    raise StudyError(f"第一个想法就没有按要求交回来，先检查智能体能不能单独运行，再用 resume 接着跑。{problem}") from problem
                answer, error = {"idea": "（没有给出可用的改动）", "files": {}}, str(problem)
            # 模型常漏掉文件末尾的换行，补上，免得补丁里多出无关的改动。
            files = {name: text if text.endswith("\n") else text + "\n" for name, text in answer["files"].items()}
            # 修复稿沿用原来的想法，它自己的说明往往只讲修了哪里。
            return {"kind": "idea", "index": index, "attempt": attempt,
                    "idea": broken["idea"] if broken else answer["idea"], "files": files, "error": error, "base": code_id(best), "calls": calls,
                    "seconds": round(time.monotonic() - started, 3)}
        idea = lab.once(Stage.HYPOTHESES, f"idea-{index}-{attempt}", ask)
        files = best | idea["files"]

        def end(outcome, screen=None, error=None):
            return lab.once(Stage.ANALYSIS, f"verdict-{index}", lambda: {
                "kind": "verdict", "index": index, "outcome": outcome, "code": code_id(files), "screen": screen,
                "error": error}), idea, files
        if idea["error"]:
            return end(NO_ANSWER, error=idea["error"])
        if code_id(files) in tried:
            return end(BROKEN, error=broken["error"]) if broken else end(REPEATED)
        tried.add(code_id(files))
        (new, old), rows = lab.values((files, best), "dev", range(plan["screen_seeds"]))
        error = next((r["error"] for r in rows[0] if r["status"] != "ok"), None)
        if error is None:
            break
        if attempt == 2:
            return end(BROKEN, error=error)
        broken = {"idea": idea["idea"], "files": idea["files"], "error": error}
    change = mean(new) - mean(old)
    return end(KEPT if change > 0 else DROPPED, change)


def _confirm(lab, chain, looks):
    """先比较最后的代码和原来的代码；证实了，再把每个留下的改动和它的前一版比。

    整体没有证实就不再往下比。这样两层加起来，出现任何假改进的概率仍不超过 ERROR_RATE。
    """
    seeds = [CONFIRM_START + i for i in range(lab.plan["max_seeds"])]

    def test(key, new, old, tests):
        def make():
            better, seen, error = lab.compare(new, old, seeds, strictness(len(looks), tests))
            return {"kind": "proof", "proven": better, "looks": seen, "error": error}
        return lab.once(Stage.ANALYSIS, key, make)

    whole = test("proof-all", chain[-1], chain[0], 1)
    lab.tell("整体" + ("得到证实" if whole["proven"] else "没有得到证实"))
    if whole["proven"] and lab.plan.get("prove_each", True):
        if len(chain) == 2:  # 只有一个改动时，它就是整体
            lab.once(Stage.ANALYSIS, "proof-1", lambda: {k: whole[k] for k in ("kind", "proven", "looks", "error")})
        else:
            for i in range(1, len(chain)):
                step = test(f"proof-{i}", chain[i], chain[i - 1], len(chain) - 1)
                lab.tell(f"第 {i} 个留下的改动：" + ("单独得到证实" if step["proven"] else "没有单独证实"))
    return whole


def _opened_before(journal, study_id, plan):
    """同样的出题方式，测试集在别的探索里开过几次。看得越多，越可能碰巧通过。"""
    count = 0
    for item in journal.list_campaigns():
        records = journal.list_artifacts(item["id"]) if item["id"] != study_id else []
        other = records[0]["content"].get("explore") if records else None
        if other and all(other[k] == plan[k] for k in ("folder", "prepare", "locked")):
            count += any(r["content"].get("split") == "test" for r in records)
    return count


def _finish(lab, chain, proof):
    """整体证实后才打开封存的测试集，只比较原来的代码和最后的代码。"""
    plan, kept = lab.plan, len(chain) - 1
    if not kept:
        return {"kind": "conclusion", "status": "没有找到改进", "test": None,
                "text": "没有找到更好的改动，测试集没有打开。"}
    if not proof["proven"]:
        why = f"复验时运行失败：{proof['error']}" if proof["error"] else "换一批种子后看不出优势"
        return {"kind": "conclusion", "status": "没有找到改进", "test": None,
                "text": f"探索时留下了 {kept} 个看起来更好的改动，但{why}，不建议采用。测试集没有打开。"}
    steps = [lab.kept[f"proof-{i}"]["proven"] for i in range(1, kept + 1) if f"proof-{i}" in lab.kept]
    head = f"留下 {kept} 个改动，整体改进得到证实，" + (
        f"其中 {sum(steps)} 个单独得到证实。" if steps else "没有逐个复验。")
    (new, old), rows = lab.values((chain[-1], chain[0]), "test", range(TEST_START, TEST_START + plan["test_seeds"]))
    error = next((r["error"] for r in rows[0] + rows[1] if r["status"] != "ok"), None)
    if error:
        return {"kind": "conclusion", "status": WAITING, "held": False, "test": None, "error": error,
                "text": head + "但在封存的测试集上运行失败，不能确认效果。"}
    diff, low, high = interval(new, old, True)
    held, same = low > 0, len({round(a - b, 12) for a, b in zip(new, old)}) == 1
    return {"kind": "conclusion", "status": WAITING, "held": held,
            "text": head + f"封存的测试集上，{plan['metric']} 从 {_shown(plan, mean(old)):.4g} 变为 "
            f"{_shown(plan, mean(new)):.4g}，优势 {diff:+.4g}，95% 区间 {low:+.4g} 至 {high:+.4g}。"
            + ("在没见过的数据上仍然成立。" if held else "在没见过的数据上不能确认有改进，建议不要采用。")
            + ("注意：每次的差距都一样，说明代码不受种子和训练数据影响；上面的区间没有反映换一批考题会怎样。" if same else "")
            + (f"注意：这份测试集之前已经打开过 {lab.opened} 次，这个结果要打折扣，最好换一份新的测试数据。" if lab.opened else ""),
            "opened_before": lab.opened,
            "test": {"old": _shown(plan, mean(old)), "new": _shown(plan, mean(new)), "diff": diff, "low": low,
                     "high": high, "seeds": plan["test_seeds"]}}


# ---------- 查看和决定 ----------

def _records(journal, study_id):
    records = journal.list_artifacts(study_id)
    if not records or "explore" not in records[0]["content"]:
        raise StudyError(f"没有找到探索 {study_id}")
    return records


def _conclusion(records):
    return next((r["content"] for r in records if r["content"].get("key") == "conclusion"), None)


def diff_text(old, new):
    """可以直接用 git apply 的改动。"""
    out = []
    for name in sorted(old):
        if old[name] != new[name]:
            for line in difflib.unified_diff(old[name].splitlines(True), new[name].splitlines(True),
                                             f"a/{name}", f"b/{name}"):
                out.append(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n")
    return "".join(out)


def overview(journal, study_id):
    """每个想法改了什么、结果如何，以及最后的合并改动。只读。"""
    records = _records(journal, study_id)
    start = records[0]["content"]
    plan, best = start["explore"], start["files"]
    ideas, kept, runs = {}, [], [r["content"] for r in records if r["stage"] == Stage.EXECUTION]
    calls, proofs = [], {}
    for r in records:
        c = r["content"]
        if c.get("kind") == "idea":
            calls += c["calls"]
            files = best | c["files"]
            ideas[c["index"]] = {"index": c["index"], "idea": c["idea"], "repaired": c["attempt"] > 1,
                                 "diff": diff_text(best, files), "files": files, "outcome": "进行中", "proof": None}
        elif c.get("kind") == "verdict":
            item = ideas[c["index"]]
            item |= {k: c[k] for k in ("outcome", "screen", "error")}
            if c["outcome"] == KEPT:
                best = item["files"]
                kept.append(item)
        elif c.get("kind") == "proof":
            proofs[c["key"].removeprefix("proof-")] = {k: c[k] for k in ("proven", "looks", "error")}
    for number, item in enumerate(kept, 1):
        item["proof"] = proofs.get(str(number))
    # 末尾没有单独证实的改动可以整段去掉：去掉后就是复验过的上一版，不用重新拼代码。
    last = max((n for n, item in enumerate(kept, 1) if item["proof"] and item["proof"]["proven"]), default=0)
    proven_diff = diff_text(start["files"], kept[last - 1]["files"]) if 0 < last < len(kept) else None
    for item in ideas.values():
        del item["files"]
    end = _conclusion(records)
    decision = next((r["content"] for r in records if r["stage"] == Stage.DECISION), None)
    return {"study": study_id, "kind": "explore", "plan": plan, "isolated": start["isolated"],
            "started": records[0]["created_at"], "look_at": schedule(plan), "ideas": list(ideas.values()),
            "status": decision["decision"] if decision else end["status"] if end else "没有跑完",
            "conclusion": end, "decision": decision, "diff": diff_text(start["files"], best),
            "proven_diff": proven_diff, "unproven_tail": len(kept) - last if proven_diff else 0,
            "kept": len(kept), "proven": sum(bool(i["proof"] and i["proof"]["proven"]) for i in kept),
            "whole": proofs.get("all"),
            "runs": len(runs), "failed": sum(r["row"]["status"] != "ok" for r in runs),
            "run_seconds": round(sum(r["row"]["seconds"] for r in runs), 1), "model_calls": len(calls),
            "tokens": sum(c["input_tokens"] + c["output_tokens"] for c in calls)}


def decide(journal, study_id, who, accept, reason):
    """人决定是否采用。只记录，不会改动用户的代码。"""
    if not who.strip() or not reason.strip():
        raise StudyError("要写明是谁、为什么")
    records = _records(journal, study_id)
    end = _conclusion(records)
    if end is None or end["status"] != WAITING:
        raise StudyError("现在没有等你确认的结果")
    if any(r["stage"] == Stage.DECISION for r in records):
        raise StudyError("已经确认过了")
    recorder(journal, study_id, records[-1]["id"])(
        Stage.DECISION, author="human", who=who.strip(), reason=reason.strip(),
        decision="采用" if accept else "不采用", conclusion=end["text"])


# ---------- 两种研究共用的入口 ----------

def _module(journal, study_id):
    records = journal.list_artifacts(study_id)
    return globals() if records and "explore" in records[0]["content"] else vars(study)


def any_overview(journal, study_id):
    return _module(journal, study_id)["overview"](journal, study_id)


def any_decide(journal, study_id, who, accept, reason):
    _module(journal, study_id)["decide"](journal, study_id, who, accept, reason)


def list_studies(journal):
    """所有比较和探索。早期演示留下的记录不算。"""
    for item in journal.list_campaigns():
        records = journal.list_artifacts(item["id"])
        if records and {"plan", "explore"} & set(records[0]["content"]):
            yield item, any_overview(journal, item["id"])
