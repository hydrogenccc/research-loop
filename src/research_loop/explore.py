"""让智能体反复改代码找改进，交出来的结论经得起复验。

探索时放手：每个想法用固定的几个种子快速比一下，更好就先留下，接着往上叠。
汇报时从严：换一批没用过的种子，先证实“整体确实更好”，再逐个标明哪些改动单独得到证实。
测试集封存到最后只开一次。模型只提想法和改代码；跑什么、留不留、何时停都由程序决定。

要改的东西也可以是个会问大模型的智能体（计划里写 model）。这时每道题各答各的，可以按题算证据（by_item）。
已经有一串提交、不需要再找想法时，用 audit 从 Git 历史里取出每一版，直接复验。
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
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from statistics import mean
from tempfile import TemporaryDirectory
from uuid import uuid4

from research_loop import sandbox, study, table
from research_loop.campaign import Artifact, Stage
from research_loop.check import _number, interval, t_quantile
from research_loop.evidence import bounds, hopeless
from research_loop.gate import Answers, Gate, key_for, money, price
from research_loop.record import recorder
from research_loop.study import WAITING, StudyError, schedule

ERROR_RATE = 0.05  # 证实的结论里，出现任何一个假改进的概率上限
CONFIRM_START = 10_000  # 复验种子从这里开始，不和探索时用过的重复
TEST_START = 90_000_000
HEADROOM = 0.7  # 探索时新代码只能用时限的七成，免得留下的改动到复验时才超时，连累其他改动
HOPE = 0.5  # 复验时的乐观程度，见 _hopeless
KEPT, DROPPED = "先留下", "没有更好"
BROKEN, COSTLY, REPEATED, NO_ANSWER = "运行失败", "太费钱", "和试过的一样", "没有给出可用的改动"
BETTER, WORSE, UNSURE = "真有用", "变差了", "看不出"  # 按题复验后的三种说法
DEFAULTS = {"lower_is_better": False, "context": "", "readable": [], "agent": [], "prove_each": True, "ideas": 12,
            "screen_seeds": 3, "first_seeds": 8, "max_seeds": 32, "test_seeds": 12, "timeout": 120, "workers": 4,
            "model": {}, "by_item": False, "lean_seeds": 6, "questions": "", "call": "agent.answer", "check": ""}
COMMANDS = {"prepare": ("{input}", "{answer}", "{seed}", "{split}"), "run": ("{input}", "{output}", "{seed}"),
            "score": ("{answer}", "{output}")}


# ---------- 计划 ----------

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
    _check_model(plan["model"])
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
    plan["locked"] = {name: _digest((folder / name).read_bytes()) for name in sorted(locked | set(plan["readable"]))}
    plan["folder"] = str(folder)
    return plan, files


def _check_model(model):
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


def _answers(journal, study_id, most=math.inf):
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
        with Gate(plan["model"], key_for(plan["model"]), answers or Answers(), [split, seed], unix) as gate:
            yield gate


def run_once(plan, files, split, seed, isolated=True, answers=None):
    """出题、运行智能体的代码、打分。三步分开，只有中间一步是智能体的代码。"""
    with TemporaryDirectory() as directory, _window(plan, split, seed, isolated, answers) as gate:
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
            readable=(at["input"],), writable=(at["output"], at["tmp"]), isolated=isolated, gate=gate)
        row = {"status": "failed", "value": None, "seconds": seconds}
        if gate:
            if gate.trouble:  # 模型服务出了故障，这次不算数。停下来，修好后接着跑
                raise OSError(gate.trouble)
            row["model"] = gate.used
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
        if isinstance(result.get("notes"), str):  # 出题人想让提想法的一方看到的话，比如答错的例子
            row["notes"] = result["notes"][:4000]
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


# ---------- 提想法 ----------

def check_proposal(answer, allowed):
    if not isinstance(answer.get("idea"), str) or not answer["idea"].strip():
        raise ValueError("缺少 idea")
    files = answer.get("files")
    if not isinstance(files, dict) or not files or not all(isinstance(v, str) and v.strip() for v in files.values()):
        raise ValueError("files 要写成 {文件名: 完整内容}")
    outside = set(files) - set(allowed)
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
    model = plan.get("model")
    keep = "函数名和参数" if plan.get("questions") else "命令行参数和输出格式"
    limits = (f"只能问 {model['name']} 这一个模型，每次运行最多问 {model['calls']} 次。" if model else "只用一个线程。")
    draft = "" if not broken else (f"上一稿“{broken['idea']}”不能用：{broken['error']}\n" + (
        "文件夹里已经是上一稿的代码。" if in_folder else f"上一稿代码：{json.dumps(broken['files'], ensure_ascii=False)}\n"))
    if plan.get("remove"):
        return (
            "现在的代码是几次改动叠起来的，其中有几次没有证实有用。请只去掉这几次改动，效果和当初没做过它们一样；"
            "要保留的改动原样留下，不要改别的地方，也不要加新东西。保留的改动要用到的几行可以留着。\n"
            f"要去掉的：{json.dumps(plan['remove']['drop'], ensure_ascii=False)}\n要保留的：{json.dumps(plan['remove']['keep'], ensure_ascii=False)}\n"
            f"{answer}{draft}{'请修好它。' if broken else ''}")
    prompt = (
        f"你在改进{'一个会问大模型的智能体' if model else '一段机器学习代码'}。目标：{plan['goal']}\n指标 {plan['metric']}，{better}。\n{plan['context']}\n"
        "每次只做一个改动，说清为什么可能有效。代码在隔离环境里运行，不能联网，只能用已有的库，"
        f"单次不能超过 {plan['timeout'] * HEADROOM:g} 秒，{limits}必须保留现有的{keep}。\n"
        f"{answer}试过的想法和结果：{json.dumps(history, ensure_ascii=False)}\n")
    if plan.get("afford"):
        prompt += f"问模型的花费：现在每千题约 {money(plan['afford']['now'])}，改完后不能超过 {money(plan['afford']['most'])}，不然剩下的钱不够检验它。\n"
    if plan.get("notes"):
        prompt += f"现在的代码在开发题上的情况：\n{plan['notes']}\n"
    return prompt + (f"{draft}请修好它，不要换想法。" if broken else "请提出一个没试过的新改动。")


def deepseek_propose(plan, files, history, broken, on_call):
    from research_loop.model import ask

    answer = ask(_prompt(plan, files, history, broken), validate=lambda a: check_proposal(a, files),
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
                    command = sandbox.hide(command, _secrets(Path(plan["folder"]), plan.get("questions")))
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
            check_proposal(answer, files)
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


def _secrets(folder, questions=None):
    """题目、答案和打分程序所在的文件夹，以及能翻出它们的 Git 历史。题目表可能放在别处，也要藏。"""
    git = subprocess.run(["git", "-C", str(folder), "rev-parse", "--path-format=absolute", "--git-common-dir"],
                         capture_output=True, text=True) if shutil.which("git") else None
    return [folder, *([Path(git.stdout.strip())] if git and git.returncode == 0 else []),
            *([(folder / questions).resolve()] if questions else [])]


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
        # 问过模型的话存在记录旁边，中断后接着跑，已经付过钱的不再问。
        self.answers = _answers(journal, study_id, plan["model"].get("budget", math.inf)) if plan.get("model") else None
        self.save = recorder(journal, study_id, records[-1]["id"])
        self.original = code_id(records[0]["content"]["files"]) if "files" in records[0]["content"] else None
        self.unit = "提交" if records[0]["content"].get("commits") else "改动"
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

    def _store(self, key, row):
        if key not in self.done:
            self.done[key] = row
            self.save(Stage.EXECUTION, code=key[0], split=key[1], seed=key[2], row=row)

    def _run(self, key, files):
        extra = (self.answers,) if self.answers else ()
        return run_once(self._limits(key), files, *key[1:], self.isolated, *extra)

    def values(self, versions, split, seeds):
        """并行跑几份代码在几个种子上的结果。返回每份代码的结果列表，已按方向换算成越大越好。"""
        seeds = list(seeds)
        jobs = {(code_id(files), split, seed): files for files in versions for seed in seeds}
        todo = {key: files for key, files in jobs.items() if key not in self.done}
        with ThreadPoolExecutor(min(self.plan["workers"], len(todo) or 1)) as pool:
            running = {pool.submit(self._run, key, files): key for key, files in todo.items()}
            try:
                for future in as_completed(running):
                    self._store(running[future], future.result())
            except BaseException:  # 不再开新的；已经在跑的等它跑完也记下来，钱已经花了
                pool.shutdown(cancel_futures=True)
                for future, key in running.items():
                    if not future.cancelled() and not future.exception():
                        self._store(key, future.result())
                raise
        sign = -1 if self.plan["lower_is_better"] else 1
        rows = [[self.done[code_id(files), split, seed] for seed in seeds] for files in versions]
        return [[None if r["value"] is None else sign * r["value"] for r in line] for line in rows], rows

    def _limits(self, key):
        code, split, seed = key
        if split != "dev" or seed >= CONFIRM_START or code == self.original:
            return self.plan
        return self.plan | {"timeout": self.plan["timeout"] * HEADROOM}

    def notes(self, files):
        """这版代码在开发题上的情况，由打分程序写。只有开发题的能给提想法的一方看。"""
        rows = [self.done.get((code_id(files), "dev", seed), {}) for seed in range(self.plan["screen_seeds"])]
        return "\n".join(r["notes"] for r in rows if r.get("notes"))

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

def explore(journal, plan=None, files=None, study_id=None, propose=None, isolated=True, tell=lambda text: None,
            commits=None, untangle=False, budget=None):
    """开始或接着跑一次探索，返回编号。propose 不填时，按计划用 agent 命令或 DeepSeek。

    给了 commits（见 read_commits）就不再找想法，直接把这些提交逐个复验。这时默认不把代码发给模型；
    untangle 表示提交缠在一起、程序拆不开时，可以让模型来拆。budget 临时换掉计划里的花费上限。
    """
    if study_id is None:
        _check_isolation(isolated)
        study_id = str(uuid4())
        journal.create_campaign(study_id, plan["goal"], datetime.now(UTC).isoformat())
        journal.append_artifact(Artifact.create(study_id, Stage.QUESTION,
                                                {"explore": plan, "files": files, "isolated": isolated}
                                                | ({"commits": commits, "untangle": untangle} if commits else {})))
    records = _records(journal, study_id)
    start = records[0]["content"]
    plan, original = start["explore"], start["files"]
    if _conclusion(records):
        raise StudyError("这次探索已经结束了")
    if budget is not None:
        plan = plan | {"model": plan["model"] | {"budget": budget}}
        _check_model(plan["model"])
    _check_isolation(start["isolated"])
    propose = propose or (agent_propose if plan.get("agent") else deepseek_propose)
    for name, digest in plan["locked"].items():
        file = Path(plan["folder"]) / name
        if not file.is_file() or _digest(file.read_bytes()) != digest:
            raise StudyError(f"{name} 在开始后被改过或删掉了，结果前后不能比较。请新开一次探索")
    lab = Lab(plan, journal, study_id, records, start["isolated"], tell)
    lab.opened = _opened_before(journal, study_id, plan, start.get("commits"))
    lab.once(Stage.EXPERIMENT_SPEC, "spec", lambda: {
        "look_at": "每批都看" if plan.get("by_item") else schedule(plan), "error_rate": ERROR_RATE,
        "test": "封存到最后，分批打开，只用来复验" if plan.get("by_item") else "封存到最后，只运行一次"})
    if start.get("commits"):
        chain = _replay(lab, original, start["commits"])
    else:
        chain = _search(lab, original, propose)
    if plan.get("by_item") and len(chain) > 1:
        _prove(lab, chain)
        _lean(lab, chain, None if start.get("commits") and not start.get("untangle") else propose)
        end = lambda: _report(lab, chain)
    else:
        proof = _confirm(lab, chain) if len(chain) > 1 else None
        end = lambda: _finish(lab, chain, proof)
    lab.once(Stage.ANALYSIS, "conclusion", end)
    return study_id


def _search(lab, original, propose):
    """反复提想法、改代码，初看更好就留下。返回每次留下后的完整代码，第一份是原来的。"""
    plan = lab.plan
    (base,), rows = lab.values((original,), "dev", range(plan["screen_seeds"]))
    error = next((r["error"] for r in rows[0] if r["status"] != "ok"), None)
    if error:
        raise StudyError(f"原来的代码就跑不通，请先修好：{error}")
    lab.tell(f"原来的代码：{plan['metric']} {_shown(plan, mean(base)):.4g}")

    chain, tried, history = [original], {code_id(original)}, []
    for index in range(plan["ideas"]):
        afford = _afford(lab, chain, index) if plan["by_item"] and "budget" in plan["model"] else None
        if afford and afford["most"] < afford["now"]:
            lab.tell("剩下的钱要留给复验，不再找新的改动")
            break
        verdict, idea, used = _try(lab, propose, index, chain[-1], tried, history, afford)
        history.append({"想法": idea["idea"], "结果": verdict["outcome"],
                        **({"平均变化": round(verdict["screen"], 5)} if verdict["screen"] is not None else {}),
                        **({"错误": verdict["error"][-200:]} if verdict["error"] else {})})
        if verdict["outcome"] == KEPT:
            chain.append(used)
        lab.tell(f"{index + 1}. {idea['idea'][:60]}：{verdict['outcome']}")
    return chain


def _replay(lab, original, commits):
    """把 Git 里的提交当成已经留下的改动，记进记录。"""
    chain = [original]
    for index, commit in enumerate(commits):
        lab.once(Stage.HYPOTHESES, f"idea-{index}-1", lambda: {
            "kind": "idea", "index": index, "attempt": 1, "idea": commit["title"], "commit": commit["id"],
            "files": commit["files"], "error": None, "base": code_id(chain[-1]), "calls": [], "seconds": 0})
        lab.once(Stage.ANALYSIS, f"verdict-{index}", lambda: {
            "kind": "verdict", "index": index, "outcome": KEPT, "code": code_id(commit["files"]), "screen": None, "error": None})
        chain.append(commit["files"])
    return chain


def _git(plan, *args):
    done = subprocess.run(["git", "-C", plan["folder"], *args], capture_output=True)
    if done.returncode:
        raise StudyError(f"Git 出错：{done.stderr.decode(errors='replace').strip()[-300:]}")
    return done.stdout


def _ends(plan, span):
    """起点取两边分叉的地方：分叉以后主分支自己的改动，不该算到这些提交头上。"""
    first, _, last = span.partition("..")
    if not first or span.startswith("-") or last.startswith((".", "-")):
        raise StudyError("提交范围要写成 起点..终点，例如 main..HEAD。起点是改动之前的那个提交")
    last = last or "HEAD"
    base = subprocess.run(["git", "-C", plan["folder"], "merge-base", first, last], capture_output=True, text=True).stdout
    return base[:12] or first, last


def left_out(plan, span):
    """提交里也改过、但不在 editable 里的文件。它们一律用现在文件夹里的，不算进来。"""
    names = _git(plan, "diff", "--name-only", "--relative", "-z", *_ends(plan, span)).decode(errors="replace").split("\0")
    return [n for n in names if n and not any(n == one or n.startswith(one + "/") for one in plan["editable"])]


def may_have_seen(plan, span):
    """题目表也在这些提交所在的仓库里，写提交的 AI 就可能看过答案。"""
    return bool(plan.get("questions")) and subprocess.run(
        ["git", "-C", plan["folder"], "cat-file", "-e", f"{_ends(plan, span)[1]}:./{plan['questions']}"], capture_output=True).returncode == 0


def read_commits(plan, span):
    """取出 span（如 main..agent）里改过 editable 的提交，返回 (起点的文件, 每个提交)。

    只有 editable 按提交取，包括新建和删掉的。出题、打分和其他文件一律用现在文件夹里的，所以提交里改了打分程序也没有用。
    """
    first, last = _ends(plan, span)
    paths, texts = [f"./{name}" for name in plan["editable"]], {}

    def files(commit):
        out = {}
        for line in filter(None, _git(plan, "ls-tree", "-r", "-z", commit, "--", *paths).decode().split("\0")):
            about, name = line.split("\t", 1)
            mode, _, blob = about.split()
            if mode.startswith("100"):  # 只要普通文件，不跟着链接走
                try:
                    texts[blob] = texts.get(blob) or _git(plan, "cat-file", "blob", blob).decode()
                except UnicodeDecodeError as error:
                    raise StudyError(f"{commit} 里的 {name} 不是文本文件，不能放在 editable 里") from error
                out[name] = texts[blob]
        return out

    log = _git(plan, "log", "--reverse", "--first-parent", "--format=%h%x00%s", f"{first}..{last}", "--", *paths).decode(errors="replace")
    before = original = files(first)
    if not original:
        raise StudyError(f"{first} 里没有 {'、'.join(plan['editable'])}。起点要选改动之前、能运行的那个提交")
    commits = []
    for line in log.splitlines():
        name, _, title = line.partition("\0")
        after = files(name)
        if after != before:
            commits.append({"id": name, "title": title[:300], "files": after})
        before = after
    if not commits:
        raise StudyError(f"{span} 里没有提交改过 {'、'.join(plan['editable'])}")
    return original, commits


def _check_isolation(isolated):
    if isolated and not sandbox.available():
        raise StudyError("这台电脑没有可用的隔离环境，不能直接运行模型写的代码。macOS 自带；Linux 请安装 bubblewrap，并允许普通用户使用")


def _shown(plan, value):
    return -value if plan["lower_is_better"] else value


def _price(lab, files):
    """这版代码在开发题上，每千题问模型花多少钱。"""
    row = lab.done[code_id(files), "dev", 0]
    return 1000 * price(lab.plan["model"]["prices"], row["model"]) / len(row["items"])


def _afford(lab, chain, index):
    """每千题现在花多少、改完后最多花多少。再贵，剩下的钱就不够试完想法、再把留下的每一版复验完。

    AI 会用烧钱的办法涨分，比如把几百条示例全塞进提示词。不先算好，就会跑到一半没钱，什么结论也没有。
    """
    plan = lab.plan

    def make():
        dev = len(lab.done[code_id(chain[0]), "dev", 0]["items"])
        proof, lean = plan["shares"][1:] if "shares" in plan else (dev * plan["test_seeds"], dev * plan["lean_seeds"])
        prices = [_price(lab, files) for files in chain]
        have = 1000 * (plan["model"]["budget"] - lab.answers.spent) - sum(prices) * proof - prices[0] * lean
        return {"kind": "afford", "now": prices[-1], "most": have / ((plan["ideas"] - index) * dev + proof + 2 * lean)}
    found = lab.kept.get(f"afford-{index}") or make()
    if found["most"] < found["now"] and len(chain) == 1:
        raise OSError(f"上限 {money(plan['model']['budget'])} 不够：现在的代码每千题约花 {money(found['now'])}，剩下的钱连一个改动都复验不完。"
                      "请在 resume 后面用 --budget 写一个更高的上限，或者减少题目")
    return lab.once(Stage.ANALYSIS, f"afford-{index}", lambda: found)  # 记下来，续跑时才会做同样的决定


def _try(lab, propose, index, best, tried, history, afford=None):
    """处理一个想法，返回 (判定, 提案, 完整代码)。跑不起来或者太费钱时，让模型改一次。"""
    plan, broken, failed = lab.plan | ({"afford": afford} if afford else {}), None, BROKEN
    for attempt in (1, 2):
        def ask():
            calls, started, error = [], time.monotonic(), None
            try:
                notes = lab.notes(best)
                answer = propose(plan | {"notes": notes} if notes else plan, best, history, broken, calls.append)
                check_proposal(answer, best)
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
            return end(failed, error=broken["error"]) if broken else end(REPEATED)
        tried.add(code_id(files))
        (new, old), rows = lab.values((files, best), "dev", range(plan["screen_seeds"]))
        error, failed, change = next((r["error"] for r in rows[0] if r["status"] != "ok"), None), BROKEN, None
        if error is None:
            change = mean(new) - mean(old)
            if change <= 0 or not afford or (cost := _price(lab, files)) <= afford["most"]:
                return end(KEPT if change > 0 else DROPPED, change)
            error, failed = f"太费钱，每千题约花 {money(cost)}，上限是 {money(afford['most'])}。请换省钱的做法，比如缩短提示词、少问几次", COSTLY
        if attempt == 2:
            return end(failed, change, error)
        broken = {"idea": idea["idea"], "files": idea["files"], "error": error}


def _confirm(lab, chain):
    """先比较最后的代码和原来的代码；证实了，再把每个留下的改动和它的前一版比。

    整体没有证实就不再往下比。这样两层加起来，出现任何假改进的概率仍不超过 ERROR_RATE。
    """
    looks, seeds = schedule(lab.plan), [CONFIRM_START + i for i in range(lab.plan["max_seeds"])]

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
                lab.tell(f"第 {i} 个{lab.unit}：" + ("单独得到证实" if step["proven"] else "没有单独证实"))
    return whole


def _watch(lab, versions, pairs, batches, full=()):
    """每版代码答同样的没见过的题，一批一批地加，直到每个比较都有结论，或者题用完。

    pairs 是 {名字: (旧版, 新版)}，平分 ERROR_RATE，所以这些结论同时成立的把握是 95%。batches 开跑前就定好，看了结果不能再加。
    full 里的比较要看差多少，不只是分好坏，所以总是做完所有题。
    """
    alpha, sign = ERROR_RATE / len(pairs), -1 if lab.plan["lower_is_better"] else 1
    found = {name: {"verdict": None, "looks": [], "error": None} for name in pairs}
    gaps, most = {name: [] for name in pairs}, len(batches)
    for count, batch in enumerate(batches, 1):
        need = sorted({v for name, pair in pairs.items() if found[name]["verdict"] is None for v in pair})
        if not need:
            break
        _, rows = lab.values([versions[v] for v in need], "test", [batch])
        row = {version: line[0] for version, line in zip(need, rows)}
        if count == 1:
            _warn_if_short(lab, row.values(), most - 1)
        for name, (old, new) in pairs.items():
            one = found[name]
            if old not in row or new not in row or one["error"]:
                continue
            if error := row[new].get("error") or row[old].get("error"):
                one["error"], verdict = error, BROKEN
            else:
                a, b = row[new]["items"], row[old]["items"]
                if set(a) != set(b):
                    raise StudyError("两版代码在同一批里答的题不一样，不能比较。同一个种子必须出同样的题")
                gaps[name] += [round(sign * (a[item] - b[item]), 9) for item in b]
                diff, low, high = bounds(gaps[name], alpha, done=count == most)
                if one["looks"]:  # 每次看到的区间同时成立，所以取交集，只会越来越窄
                    was = one["looks"][-1]
                    if max(low, was["low"]) <= min(high, was["high"]):
                        low, high = max(low, was["low"]), min(high, was["high"])
                one["looks"].append({"items": len(gaps[name]), "changed": sum(1 for g in gaps[name] if g), "diff": diff, "low": low, "high": high,
                                     "level": round(100 - 100 * alpha, 3)})
                early = name not in full and count >= 3 and hopeless(gaps[name], alpha, len(gaps[name]) / count * most)
                verdict = (None if name in full and count < most else
                           BETTER if low > 0 else WORSE if high < 0 else UNSURE if early or count == most else None)
            # 停了以后，别的比较还在加题，白得的结果接着用：区间会更窄，先前看不到希望的也可能认出来。
            if one["verdict"] in (None, UNSURE):
                one["verdict"] = verdict
    return {name: {"kind": "proof", "proven": one["verdict"] == BETTER} | one for name, one in found.items()}


def _warn_if_short(lab, rows, left):
    """第一批答完，就能估出其余的还要花多少。不够就提前说，免得做到一半才停。"""
    model = lab.plan.get("model") or {}
    if "budget" in model:
        need = left * sum(price(model["prices"], row["model"]) for row in rows if row.get("model"))
        have = model["budget"] - lab.answers.spent
        if need > have:
            lab.tell(f"注意：题全部答完最多还要花约 {money(need)}，上限只剩 {money(have)}，可能做到一半就停。停下后可以用 resume --budget 提高上限接着跑")


def _prove(lab, chain):
    """按题复验：整体和每个留下的改动。"""
    last = len(chain) - 1
    pairs = {"all": (0, last)}
    if last > 1 and lab.plan["prove_each"]:
        pairs |= {str(i): (i - 1, i) for i in range(1, last + 1)}
    if any(f"proof-{name}" not in lab.kept for name in pairs):
        found = _watch(lab, chain, pairs, range(lab.plan["test_seeds"]))
        if last == 1:  # 只有一个改动时，它就是整体
            found["1"] = found["all"]
        for name, one in found.items():
            lab.once(Stage.ANALYSIS, f"proof-{name}", lambda: one)
            lab.tell(("整体" if name == "all" else f"第 {name} 个{lab.unit}") + f"：{one['verdict']}")
    return lab.kept["proof-all"]


def _undo(files, new, old):
    """从 files 里去掉 old 到 new 的这一步。和后面的改动缠在一起、去不干净时返回 None。"""
    out = dict(files)
    with TemporaryDirectory() as directory:
        paths = [Path(directory, name) for name in ("now", "new", "old")]
        for name in new.keys() | old.keys():
            versions = files.get(name), new.get(name), old.get(name)
            if versions[1] == versions[2]:
                continue
            if None in versions:  # 这一步新建或删掉了整个文件：后来没再动过，才能直接还原
                if versions[0] != versions[1]:
                    return None
                out.pop(name, None)
                out |= {name: old[name]} if name in old else {}
                continue
            for path, text in zip(paths, versions):
                path.write_text(text, encoding="utf-8")
            done = subprocess.run(["git", "merge-file", "-p", *paths], capture_output=True, text=True)
            if done.returncode:
                return None
            out[name] = done.stdout
            if name.endswith(".py"):
                try:
                    compile(out[name], name, "exec")
                except SyntaxError:
                    return None
    return out


def _untangle(lab, chain, files, drop, keep, propose):
    """让模型从 files 里去掉 drop 这几步，留下 keep。拆得对不对不用相信它，后面会换新题检验。拆不成返回 None。"""
    titles = [lab.kept[f"idea-{v['index']}-1"]["idea"] for v in lab.kept.values()
              if v.get("kind") == "verdict" and v["outcome"] == KEPT]

    def about(steps):
        return [{"说明": titles[i - 1], "补丁": diff_text(chain[i - 1], chain[i])} for i in steps]
    plan, broken = lab.plan | {"remove": {"drop": about(drop), "keep": about(keep)}}, None
    for attempt in (1, 2):
        def ask():
            calls, error = [], None
            try:
                answer = propose(plan, files, [], broken, calls.append)
                check_proposal(answer, files)
            except ValueError as problem:
                answer, error = {"idea": "", "files": {}}, str(problem)
            made = {name: text if text.endswith("\n") else text + "\n" for name, text in answer["files"].items()}
            return {"kind": "untangle", "idea": answer["idea"], "files": made, "error": error, "calls": calls}
        answer = lab.once(Stage.HYPOTHESES, f"untangle-{attempt}", ask)
        new = files | answer["files"]
        if answer["error"] or new == files:
            return None
        _, rows = lab.values((new,), "dev", range(plan["screen_seeds"]))
        error = next((r["error"] for r in rows[0] if r["status"] != "ok"), None)
        if not error:
            return new
        broken = {"idea": answer["idea"], "files": answer["files"], "error": error}
    return None


def _lean(lab, chain, propose):
    """只留真有用的改动，做成精简版，再换一批新题，和原来的、全部留下的各比一次。

    去掉哪些是看着前一批题定的，所以必须换新题，不然精简版会占便宜。程序拆不开的，有 propose 就让模型拆。
    """
    plan = lab.plan
    steps = {i: lab.kept.get(f"proof-{i}") for i in range(1, len(chain))}
    if not plan["lean_seeds"] or not all(steps.values()) or not any(s["proven"] for s in steps.values()):
        return

    def make():
        files, gone, stuck, by_model = chain[-1], [], [], []
        for i in sorted(steps, reverse=True):  # 从后往前去，前面的才不会被后面的挡住
            if not steps[i]["proven"]:
                less = _undo(files, chain[i], chain[i - 1])
                files = less or files
                (gone if less else stuck).insert(0, i)
        if stuck and propose:
            split = _untangle(lab, chain, files, stuck, [i for i in steps if steps[i]["proven"]], propose)
            if split:
                files, gone, stuck, by_model = split, sorted(gone + stuck), [], stuck
        return {"kind": "lean", "files": files, "gone": gone, "stuck": stuck, "by_model": by_model}
    made = lab.once(Stage.HYPOTHESES, "lean", make)
    if not made["gone"]:
        return
    if "proof-lean" not in lab.kept or "proof-lean-all" not in lab.kept:
        first = plan["test_seeds"]
        found = _watch(lab, [chain[0], chain[-1], made["files"]], {"lean": (0, 2), "lean-all": (1, 2)},
                       range(first, first + plan["lean_seeds"]), full=("lean", "lean-all"))
        for name, one in found.items():
            lab.once(Stage.ANALYSIS, f"proof-{name}", lambda: one)
    lab.tell(f"精简版去掉了第 {'、'.join(map(str, made['gone']))} 个{lab.unit}，和原来的比：{lab.kept['proof-lean']['verdict']}")


def _averages(lab, versions, batches):
    _, rows = lab.values(versions, "test", batches)
    return [mean(x for r in line for x in r["items"].values()) for line in rows]


def _report(lab, chain):
    """按题复验的结论。复验用的就是封存的题，所以不用再另开测试集。"""
    plan, whole, changes, unit = lab.plan, lab.kept["proof-all"], len(chain) - 1, lab.unit
    commits = unit == "提交"
    verdicts = [lab.kept[f"proof-{i}"]["verdict"] for i in range(1, changes + 1) if f"proof-{i}" in lab.kept]
    head = f"复验了 {changes} 个提交。" if commits else f"留下 {changes} 个改动。"
    each = "逐个看：" + "，".join(f"{verdicts.count(v)} 个{v}" for v in (BETTER, WORSE, UNSURE, BROKEN) if v in verdicts) + "。"
    lean, checked = lab.kept.get("lean"), lab.kept.get("proof-lean")
    held = bool(checked and checked["proven"]) or whole["proven"]
    done = "复验完了" if commits else WAITING if held else "没有找到改进"
    if not whole["looks"]:
        return {"kind": "conclusion", "status": done, "held": held, "test": None, "error": whole["error"],
                "text": f"{head}在没见过的题上运行失败，不能确认整体效果。{each if verdicts else ''}"}
    look = whole["looks"][-1]
    new, old = _averages(lab, (chain[-1], chain[0]), range(len(whole["looks"])))
    said = {BETTER: "整体确实更好", WORSE: "整体反而变差了", UNSURE: "整体看不出差别", BROKEN: "之后运行失败，整体不能确认"}[whole["verdict"]]
    text = (f"{head}在 {look['items']} 道没见过的题上，{plan['metric']} 从 {old:.4g} 变为 {new:.4g}，"
            f"优势 {look['diff']:+.4g}，区间 {look['low']:+.4g} 至 {look['high']:+.4g}，{said}。" + (each if verdicts else "")
            + "这些结论同时成立的把握是 95%。")
    if checked and checked["looks"]:
        versus = lab.kept["proof-lean-all"]
        a, b = checked["looks"][-1], versus["looks"][-1]
        text += (f"\n精简版去掉了第 {'、'.join(map(str, lean['gone']))} 个{unit}。换 {b['items']} 道新题再验：比原来 {a['diff']:+.4g}"
                 f"（{a['low']:+.4g} 至 {a['high']:+.4g}），比全部留下 {b['diff']:+.4g}（{b['low']:+.4g} 至 {b['high']:+.4g}）。")
        if lean["by_model"]:
            text += f"第 {'、'.join(map(str, lean['by_model']))} 个和别的改动缠在一起，是让模型拆开的。"
        if versus["verdict"] == WORSE:
            text += "精简版明显不如全部留下，说明去掉的里面有真有用的，建议全部留下。"
    if lean and lean["stuck"]:
        text += f"第 {'、'.join(map(str, lean['stuck']))} 个{unit}和别的改动缠在一起，没法自动去掉。"
    if not commits and not held:
        text += "不建议采用。"
    if lab.opened:
        text += f"注意：这些题之前已经用过 {lab.opened} 次，结果要打折扣，最好换一批新题。"
    return {"kind": "conclusion", "status": done, "held": held, "opened_before": lab.opened, "text": text,
            "test": {"old": old, "new": new, "diff": look["diff"], "low": look["low"], "high": look["high"],
                     "items": look["items"]}}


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
        if other and all(other[k] == plan[k] for k in ("folder", "prepare", "locked")):
            count += any(r["content"].get("split") == "test" for r in records)
    return count


def _finish(lab, chain, proof):
    """整体证实后才打开封存的测试集，只比较原来的代码和最后的代码。"""
    plan, kept, commits = lab.plan, len(chain) - 1, lab.unit == "提交"
    if not kept:
        return {"kind": "conclusion", "status": "没有找到改进", "test": None,
                "text": "没有找到更好的改动，测试集没有打开。"}
    if not proof["proven"]:
        why = f"复验时运行失败：{proof['error']}" if proof["error"] else "换一批种子后看不出优势"
        return {"kind": "conclusion", "status": "没有找到改进", "test": None,
                "text": (f"复验了 {kept} 个提交，" if commits else f"探索时留下了 {kept} 个看起来更好的改动，")
                + f"但{why}，不建议采用。测试集没有打开。"}
    steps = [lab.kept[f"proof-{i}"]["proven"] for i in range(1, kept + 1) if f"proof-{i}" in lab.kept]
    head = f"{'复验了' if commits else '留下'} {kept} 个{lab.unit}，整体改进得到证实，" + (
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
    for name in sorted(old.keys() | new.keys()):
        if old.get(name) != new.get(name):
            for line in difflib.unified_diff(old.get(name, "").splitlines(True), new.get(name, "").splitlines(True),
                                             f"a/{name}" if name in old else "/dev/null", f"b/{name}" if name in new else "/dev/null"):
                out.append(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n")
    return "".join(out)


def overview(journal, study_id):
    """每个想法改了什么、结果如何，以及最后的合并改动。只读。"""
    records = _records(journal, study_id)
    start = records[0]["content"]
    plan, best = start["explore"], start["files"]
    ideas, kept, runs = {}, [], [r["content"] for r in records if r["stage"] == Stage.EXECUTION]
    calls, proofs, lean, stuck = [], {}, None, []
    for r in records:
        c = r["content"]
        if c.get("kind") == "idea":
            calls += c["calls"]
            files = c["files"] if c.get("commit") else best | c["files"]  # 提交里是全部文件，想法里只有改过的
            ideas[c["index"]] = {"index": c["index"], "idea": c["idea"], "commit": c.get("commit"), "repaired": c["attempt"] > 1,
                                 "diff": diff_text(best, files), "files": files, "outcome": "进行中", "proof": None}
        elif c.get("kind") == "verdict":
            item = ideas[c["index"]]
            item |= {k: c[k] for k in ("outcome", "screen", "error")}
            if c["outcome"] == KEPT:
                best = item["files"]
                kept.append(item)
        elif c.get("kind") == "untangle":
            calls += c["calls"]
        elif c.get("kind") == "lean":
            stuck = c["stuck"]
            if c["gone"]:
                lean = {k: c[k] for k in ("gone", "stuck", "by_model")} | {
                    "diff": diff_text(start["files"], c["files"]), "code": code_id(c["files"])}
        elif c.get("kind") == "proof":
            proofs[c["key"].removeprefix("proof-")] = {k: c.get(k) for k in ("proven", "verdict", "looks", "error")}
    costs = _costs(plan, runs)
    for number, item in enumerate(kept, 1):
        item["proof"] = proofs.get(str(number))
        item["cost"] = costs.get(code_id(item["files"]))
    # 末尾没有单独证实的改动可以整段去掉：去掉后就是复验过的上一版，不用重新拼代码。
    last = max((n for n, item in enumerate(kept, 1) if item["proof"] and item["proof"]["proven"]), default=0)
    proven_diff = diff_text(start["files"], kept[last - 1]["files"]) if 0 < last < len(kept) else None
    if lean:
        lean |= {"proof": proofs.get("lean"), "versus": proofs.get("lean-all"), "cost": costs.get(lean.pop("code"))}
    for item in ideas.values():
        del item["files"]
    end = _conclusion(records)
    decision = next((r["content"] for r in records if r["stage"] == Stage.DECISION), None)
    return {"study": study_id, "kind": "explore", "plan": plan, "isolated": start["isolated"],
            "audit": bool(start.get("commits")), "cost": costs.get(code_id(start["files"])),
            "started": records[0]["created_at"], "look_at": schedule(plan), "ideas": list(ideas.values()),
            "status": decision["decision"] if decision else end["status"] if end else "没有跑完",
            "conclusion": end, "decision": decision, "diff": diff_text(start["files"], best),
            "proven_diff": lean["diff"] if lean else proven_diff, "lean": lean, "stuck": stuck,
            "unproven_tail": len(kept) - last if proven_diff and not lean else 0,
            "kept": len(kept), "proven": sum(bool(i["proof"] and i["proof"]["proven"]) for i in kept),
            "whole": proofs.get("all"),
            "runs": len(runs), "failed": sum(r["row"]["status"] != "ok" for r in runs),
            "run_seconds": round(sum(r["row"]["seconds"] for r in runs), 1), "model_calls": len(calls),
            "paid": round(_answers(journal, study_id).spent, 4) if plan.get("model") else 0,
            "tokens": sum(c["input_tokens"] + c["output_tokens"] for c in calls)}


def _costs(plan, runs):
    """每版代码平均每道题问几次模型、用多少 token。只算没见过的题，答的题一样才能互相比。"""
    total = {}
    for r in runs:
        row = r["row"]
        if r["split"] == "test" and row.get("model") and row.get("items"):
            one = total.setdefault(r["code"], dict.fromkeys(("questions", "calls", "input", "cached", "output"), 0))
            one["questions"] += len(row["items"])
            for name in ("calls", "input", "cached", "output"):
                one[name] += row["model"][name]
    prices, out = (plan.get("model") or {}).get("prices"), {}
    for code, one in total.items():
        n = one.pop("questions")
        out[code] = {name: round(value / n, 2) for name, value in one.items()}
        if prices:  # 每千道题的价钱
            out[code]["price"] = round(1000 * price(prices, one) / n, 4)
    return out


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
