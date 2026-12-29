"""把一次运行失败说清楚：先说最要紧的一行，再告诉用户该改计划的哪里。"""

from __future__ import annotations

import re
from pathlib import Path

from research_loop.source import module_file

OFFLINE = (r"Operation not permitted|Network is unreachable|nodename nor servname|name resolution|Name or service not known"
           r"|Connection refused|ConnectError|APIConnectionError|Failed to resolve")


def explain(plan, error):
    """error 是记录里的报错，可能是长长一段。最后一行通常就是原因。"""
    error = error or "没有说原因"
    lines = [line.strip() for line in error.splitlines() if line.strip()]
    why = next((line for line in lines if line.startswith("问模型时被拒绝：")), "")
    said = next((line for line in reversed(lines) if re.match(r"[\w.]+: |退出码|每道题都出错", line)), lines[-1])
    if error.startswith("输出无法打分") and said != lines[0]:
        said = "输出无法打分：" + said
    hint = _hint(plan, error)
    return "。".join(part for part in (said[:300], why if why.partition("：")[2] not in said else "", hint) if part)


def _hint(plan, error):
    folder = Path(plan["folder"])
    if found := re.search(r"No module named '([\w.]+)'", error):
        name = found[1]
        file = module_file(name, lambda file: (folder / file).is_file() or None)
        if file in plan["locked"] and file not in plan["readable"]:
            return f"{file} 负责出题或打分，不给代码用"
        if file:
            return f"你的文件夹里有 {file}，但没有带给代码。把它写进 readable 就会带上"
        return f"运行 research-loop 的 Python 环境里没有 {name}。它要是第三方库，请装进同一个环境；在 GitHub Action 里用 requirements 写明依赖"
    if found := re.search(r"(?:No such file or directory|not permitted|Permission denied): '([^']+)'", error):
        name = found[1].rpartition("/code/")[2]  # 代码副本在临时文件夹的 code 里
        if name == plan["questions"]:
            return "题目表里有标准答案，不给代码看"
        if not name.startswith("/") and (folder / name).exists():
            return f"代码要用 {name}，计划里没有写。把它写进 readable（只能看）或者 editable（AI 可以改）就会带上"
        return "隔离环境里只有代码和计划里写明的文件。要用别的文件，就放进计划所在的文件夹，写进 readable" if name.startswith("/") else ""
    if "openaipublic.blob.core.windows.net" in error:
        found = re.search(r"/encodings/(\w+)\.tiktoken", error)  # 只有 gpt2 的地址不是这个样子
        return ("tiktoken 的词表要先联网下载好。在外面运行一次 "
                f"python -c \"import tiktoken; tiktoken.get_encoding('{found[1] if found else 'gpt2'}')\"，隔离环境里就有了")
    if "huggingface.co" in error:
        return "隔离环境不能联网，也看不到下载过的 Hugging Face 模型。向量模型可以用 Ollama 这类工具开成服务，把地址写进计划的 embedding"
    if re.search(OFFLINE, error):
        return "隔离环境不能联网，只能用 ask，或者按环境变量 OPENAI_BASE_URL 里的地址问模型"
    if re.match(r"超过 [\d.]+ 秒", error):
        return "这是答完一整批题的时限，智能体比较慢时，在计划里把 timeout 写大一些"
    if "次模型，已经用完" in error:
        return "每道题要问很多次的话，在计划的 model 里把 calls 写大一些"
    if "required positional argument" in error:
        return "参数名要和题目表的列名一样。起点那一版没有用到的列，后来的版本也看不到；要多给几列，就在计划里写 columns"
    if found := re.search(r"module '([\w.]+)' has no attribute '(\w+)'", error):
        return f"这一版的 {found[1]} 里没有 {found[2]}。可以把答题的函数单独写成一个新文件，再用 call 指过去：它不在提交里，每一版都会用上"
    return ""
