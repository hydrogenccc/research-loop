"""向模型或外部智能体要一个新想法。它们只提想法和改代码，看不到答案、打分程序和复验用的题。"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from research_loop import sandbox
from research_loop.gate import money
from research_loop.lab import HEADROOM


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
    model = plan.get("model") or {}
    keep = "函数名和参数" if plan.get("questions") else "命令行参数和输出格式"
    limits = ((f"只能问 {model['name']} 这一个模型，每次运行最多问 {model['calls']} 次。" if "name" in model else "")
              + (f"算向量只能用 {model['embedding']['name']}。" if "embedding" in model else "")
              + (f"重排只能用 {model['rerank']['name']}。" if "rerank" in model else "")) or "只用一个线程。"
    draft = "" if not broken else (f"上一稿“{broken['idea']}”不能用：{broken['error']}\n" + (
        "文件夹里已经是上一稿的代码。" if in_folder else f"上一稿代码：{json.dumps(broken['files'], ensure_ascii=False)}\n"))
    if plan.get("remove"):
        return (
            "现在的代码是几次改动叠起来的，其中有几次没有证实有用。请只去掉这几次改动，效果和当初没做过它们一样；"
            "要保留的改动原样留下，不要改别的地方，也不要加新东西。保留的改动要用到的几行可以留着。\n"
            f"要去掉的：{json.dumps(plan['remove']['drop'], ensure_ascii=False)}\n要保留的：{json.dumps(plan['remove']['keep'], ensure_ascii=False)}\n"
            f"{answer}{draft}{'请修好它。' if broken else ''}")
    prompt = (
        f"你在改进{'一个会问大模型的智能体' if 'name' in model else '一段用向量检索的代码' if model else '一段机器学习代码'}。目标：{plan['goal']}\n指标 {plan['metric']}，{better}。\n{plan['context']}\n"
        "每次只做一个改动，说清为什么可能有效。代码在隔离环境里运行，不能联网，只能用已有的库，"
        f"单次不能超过 {plan['timeout'] * HEADROOM:g} 秒，{limits}必须保留现有的{keep}。\n"
        f"{answer}试过的想法和结果：{json.dumps(history, ensure_ascii=False)}\n")
    if plan.get("afford"):
        prompt += f"问模型的花费：现在每千题约 {money(plan['afford']['now'])}，改完后不能超过 {money(plan['afford']['most'])}，不然剩下的钱不够检验它。\n"
    if plan.get("readable"):
        prompt += f"代码旁边还有这些文件，能用不能改：{'、'.join(plan['readable'][:30])}\n"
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
