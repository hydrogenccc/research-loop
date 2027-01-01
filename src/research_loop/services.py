"""计划里写的模型服务和工具：地址、密钥、单价，以及有没有写错。"""

from __future__ import annotations

import os
import re
from pathlib import Path

from dotenv import dotenv_values

from research_loop import AuditError

DEEPSEEK = "https://api.deepseek.com"
CHAT, RESPONSES, MESSAGES, VECTORS, RANKS = "/chat/completions", "/responses", "/messages", "/embeddings", "/rerank"
TALKS = {"chat": CHAT, "responses": RESPONSES, "messages": MESSAGES}  # 计划里 model.api 的写法
NUMBER = (int, float)
MODEL = {"name": str, "api": str, "calls": int, "url": str, "key": str, "options": dict, "prices": dict, "budget": NUMBER, "embedding": dict, "rerank": dict}
SERVICE = {"name": str, "url": str, "key": str, "options": dict, "price": NUMBER}
TOOL = {"url": str, "key": str, "calls": int, "price": NUMBER}


def services(model):
    """model 用到哪几家服务，按 {接口: 服务} 返回。对话不管用哪种接口，都记在 CHAT 下。向量和重排没写地址，就和对话用同一家。"""
    found = {CHAT: model} if "name" in model else {}
    for path, kind in ((VECTORS, "embedding"), (RANKS, "rerank")):
        if kind in model:
            found[path] = {name: model[name] for name in ("url", "key") if name in model} | model[kind]
    return found


def address(service, path):
    """计划里的地址写到接口名前面为止。重排接口的结尾各家不一样，有的是 /reranks，所以也可以写全。"""
    url = service.get("url", DEEPSEEK).rstrip("/")
    return url if url.endswith((RANKS, RANKS + "s")) else url + path


def key_name(service):
    """密钥叫什么。用的是别家服务、又没写 key，就不带密钥：本机的模型服务用不着，也免得把 DeepSeek 的发给别人。"""
    return service.get("key") or ("DEEPSEEK_API_KEY" if service.get("url", DEEPSEEK).startswith(DEEPSEEK) else "")


def key_for(service):
    """密钥先从 RESEARCH_MODEL_ENV 指向的文件里找，再看环境变量，最后看当前文件夹里的 .env。"""
    name = key_name(service)
    if not name:
        return ""

    def written(path):
        return dotenv_values(path, interpolate=False).get(name) if Path(path).is_file() else None
    found = written(os.environ.get("RESEARCH_MODEL_ENV", "")) or os.environ.get(name) or written(".env")
    if not found:
        raise OSError(f"没有找到密钥 {name}。在当前文件夹的 .env 里写一行 {name}=你的密钥，或者把它设成环境变量")
    return found


def price(prices, used):
    """这些 token 一共多少钱，加上重排和工具花的。单价是每百万 token 的。"""
    prices = prices or {"input": 0, "cached": 0, "output": 0}
    return ((used["input"] - used["cached"]) * prices["input"] + used["cached"] * prices["cached"]
            + used["output"] * prices["output"]) / 1e6 + used.get("ranks", 0) + used.get("tools", 0)


def check_model(model):
    """对话模型要写 name 和 calls（每次运行最多问几次，用题目表时可以不写），向量模型写在 embedding 里，重排模型写在 rerank 里，用到哪种写哪种。"""
    _fields(model, MODEL, "model")
    if model and not {"name", "embedding", "rerank"} & set(model):
        raise AuditError("model 里要有 name（模型名）；不问对话模型的话，只写 embedding 或 rerank")
    if model.get("api", "chat") not in TALKS:
        raise AuditError(f"model 里的 api 只能是 {'、'.join(TALKS)}")
    prices = model.get("prices", {})
    if prices and (set(prices) != {"input", "cached", "output"} or any(isinstance(p, bool) or not isinstance(p, NUMBER) or p < 0 for p in prices.values())):
        raise AuditError("prices 要写明 input、cached、output，单位是每百万 token 的价格")
    for kind, path, what in (("embedding", VECTORS, "向量"), ("rerank", RANKS, "重排")):
        if kind not in model:
            continue
        _fields(model[kind], SERVICE, kind)
        if "name" not in model[kind]:
            raise AuditError(f"{kind} 里要有 name（{what}模型的名字）")
        if services(model)[path].get("url", DEEPSEEK).startswith(DEEPSEEK):
            raise AuditError(f"{kind} 里要写 url（{what}服务的地址，到 {path} 前面为止）和 key（密钥的变量名）。默认的 DeepSeek 没有{what}接口")
        if "budget" in model and "price" not in model[kind]:
            raise AuditError(f"写了 budget，{kind} 里就要写 price（每百万 token 的价格），不收费就写 0")
    if "budget" in model and (model["budget"] <= 0 or "name" in model and not prices):
        raise AuditError("budget（最多花多少钱）要大于 0，还要写明 prices，不然算不出花了多少")


def check_tools(tools, model):
    """智能体要用的外部 HTTP 接口，比如联网搜索：{名字: {url, key, price, calls}}。"""
    for name, tool in tools.items():
        if not re.fullmatch(r"[A-Za-z0-9_-]+", name):
            raise AuditError(f"工具的名字只能用字母、数字、横线和下划线，{name} 不行")
        _fields(tool, TOOL, f"tools 里的 {name}")
        if not re.match(r"https?://[^/]+", tool.get("url", "")):
            raise AuditError(f"tools 里的 {name} 要写 url，以 http:// 或 https:// 开头")
        if "budget" in model and "price" not in tool:
            raise AuditError(f"写了 budget，tools 里的 {name} 就要写 price（每次多少钱），不收费就写 0")


def _fields(given, known, where):
    if not isinstance(given, dict) or set(given) - set(known):
        raise AuditError(f"{where} 要写成对象，字段只能是 {'、'.join(known)}")
    for name, value in given.items():
        if (not isinstance(value, known[name]) or isinstance(value, bool) or not value and name != "price"
                or isinstance(value, NUMBER) and value < 0):
            raise AuditError(f"{where} 里的 {name} 写得不对")
