"""给隔离环境留一个只能问模型的小窗口。

智能体写的代码不能联网。可要改进的东西本身是个智能体时，它总得问模型，于是由外面的程序代问：
密钥留在外面；模型固定，换不了更强的；每次运行最多问几次是定好的；用了多少 token 都记下来。

几版代码答同一批题时，一模一样的提问只真的问一次，回答共用。这样版本之间的差别只来自改动本身，
不来自模型两次回答不一样，也省钱。同一次运行里重复问同一句话，仍然各问各的。

窗口说的是 OpenAI 的格式，用 openai 等常见库写的智能体不用改代码，读环境变量就能连上。
"""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import os
import secrets
import socket
import socketserver
import sqlite3
import threading
import time
import urllib.error
from collections import Counter
from concurrent.futures import Future
from http.client import HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.request import Request, urlopen

from dotenv import dotenv_values

DEEPSEEK = "https://api.deepseek.com"
BIGGEST = 2_000_000  # 一次提问最多这么多字节
WAITS = (1, 2, 4, 8, 16)  # 服务繁忙时隔几秒再问


class Refused(Exception):
    """模型服务说这次提问本身有问题，算代码的错。"""


def key_for(model):
    """密钥先从 RESEARCH_MODEL_ENV 指向的文件里找，再从环境变量里找。"""
    name, path = model.get("key", "DEEPSEEK_API_KEY"), os.environ.get("RESEARCH_MODEL_ENV", "")
    found = (dotenv_values(path, interpolate=False).get(name) if Path(path).is_file() else None) or os.environ.get(name)
    if not found:
        raise OSError(f"没有找到密钥 {name}。把它设成环境变量，或者填进 .env 再把 RESEARCH_MODEL_ENV 指向它")
    return found


def price(prices, used):
    """这些 token 一共多少钱。单价是每百万 token 的。"""
    return ((used["input"] - used["cached"]) * prices["input"] + used["cached"] * prices["cached"]
            + used["output"] * prices["output"]) / 1e6


def money(amount):
    return f"{amount:.3g}" if amount < 1000 else f"{amount:.0f}"


class Answers:
    """问过的提问和回答，还有花了多少钱。中断后接着跑，已经付过钱的不再问。

    study 是哪次实验在花钱，most 是它最多能花多少。同时在跑的几次运行共用一本账。
    """

    def __init__(self, path=":memory:", study="", most=math.inf):
        self.lock, self.asking, self.study, self.most = threading.Lock(), {}, study, most
        self.db = sqlite3.connect(path, check_same_thread=False)
        with self.lock, self.db:
            self.db.execute("CREATE TABLE IF NOT EXISTS answers (id TEXT PRIMARY KEY, reply TEXT NOT NULL)")
            self.db.execute("CREATE TABLE IF NOT EXISTS spent (study TEXT NOT NULL, money REAL NOT NULL)")

    @property
    def spent(self):
        with self.lock:
            return self.db.execute("SELECT TOTAL(money) FROM spent WHERE study = ?", (self.study,)).fetchone()[0]

    def pay(self, money):
        with self.lock, self.db:
            self.db.execute("INSERT INTO spent VALUES (?, ?)", (self.study, money))

    def check(self):
        """每次提问前都看一眼。到了上限就不再问，最多多花已经问出去、还没回来的那几次。"""
        if self.most < math.inf and (spent := self.spent) >= self.most:
            raise OSError(f"问模型已经花了 {money(spent)}，到了上限 {money(self.most)}。想继续就在 resume 后面用 --budget 写一个更高的上限")

    def get(self, name, ask):
        """返回 (回答, 是不是这次新问的)。几处同时要同一个回答时，只有一处真的去问。"""
        with self.lock:
            row = self.db.execute("SELECT reply FROM answers WHERE id = ?", (name,)).fetchone()
            if row:
                return json.loads(row[0]), False
            future, mine = self.asking.get(name), False
            if future is None:
                future, mine = self.asking.setdefault(name, Future()), True
        if not mine:
            return future.result(), False
        try:
            reply = ask()
            with self.lock, self.db:
                self.db.execute("INSERT INTO answers VALUES (?, ?)", (name, json.dumps(reply, ensure_ascii=False)))
            future.set_result(reply)
            return reply, True
        except BaseException as error:
            future.set_exception(error)  # 失败的不留，下次重新问
            raise
        finally:
            with self.lock:
                del self.asking[name]


class _Server(ThreadingHTTPServer):
    request_queue_size = 512  # 智能体会同时问很多题。默认只排 5 个，多出来的会被断开，像是它答错了
    daemon_threads = True


class _Unix(_Server):
    """Linux 的隔离环境有自己的网络，够不着外面的端口，只能走文件。"""
    address_family = getattr(socket, "AF_UNIX", None)

    def server_bind(self):
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = "gate", 0


class Gate:
    """一次运行用一个窗口。scope 相同的几次运行，同样的提问共用回答。"""

    def __init__(self, model, key, answers, scope, unix=None):
        self.model, self.key, self.answers, self.scope = model, key, answers, scope
        self.token, self.lock, self.seen = secrets.token_urlsafe(24), threading.Lock(), Counter()
        # 前几项按代码问了多少算，不管是不是重复的；paid 是真花出去的钱，重复的提问不另花钱
        self.used = {"calls": 0, "reused": 0, "input": 0, "cached": 0, "output": 0, "paid": 0}
        self.trouble = None  # 模型服务本身出了故障。这时不能怪到代码头上
        self.over = 0  # 次数用完以后又问了几次
        self.refused = ""  # 第一次拒绝提问的原因。有的库只报状态码，靠它才说得清
        self.unix = unix
        self.server = _Unix(str(unix), self._handler()) if unix else _Server(("127.0.0.1", 0), self._handler())
        self.port = None if unix else self.server.server_port

    def __enter__(self):
        threading.Thread(target=self.server.serve_forever, args=(0.05,), daemon=True).start()
        return self

    def __exit__(self, *_):
        self.server.shutdown()
        self.server.server_close()

    def env(self):
        address = {} if self.unix else {"OPENAI_BASE_URL": f"http://127.0.0.1:{self.port}/v1"}
        return address | {"OPENAI_API_KEY": self.token, "OPENAI_MODEL": self.model["name"],
                          "NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"}

    def _handler(gate):
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = {}
                try:
                    size = int(self.headers.get("Content-Length") or 0)
                    if not hmac.compare_digest(self.headers.get("Authorization", ""), "Bearer " + gate.token):
                        status, reply = 401, "密钥不对"
                    elif not self.path.endswith("/chat/completions"):
                        status, reply = 404, f"这个窗口只支持 /chat/completions，不支持 {self.path[:100].removeprefix('/v1')}"
                    elif not 0 < size <= BIGGEST:
                        status, reply = 413, f"一次提问不能超过 {BIGGEST} 字节"
                    else:
                        body = json.loads(self.rfile.read(size))
                        status, reply = gate.answer(body)
                except (ValueError, AttributeError, TypeError) as error:
                    status, reply = 400, f"提问的格式不对：{error}"
                if isinstance(reply, str):
                    gate.refused = gate.refused or reply
                    reply = {"error": {"message": reply, "type": "gate"}}
                stream = status == 200 and body.get("stream")
                data = _as_stream(reply, body.get("stream_options")) if stream else json.dumps(reply, ensure_ascii=False).encode()
                self.send_response(status)
                self.send_header("Content-Type", "text/event-stream" if stream else "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *_):
                pass

        return Handler

    def answer(self, body):
        """返回 (状态码, 回答或出错说明)。"""
        if body.get("model", self.model["name"]) != self.model["name"]:
            return 403, f"这次实验固定用 {self.model['name']}，不能换成 {body['model']}"
        # 要流式输出的，也是一次问完再分段给它，这样回答才能记下来共用
        body = {k: v for k, v in body.items() if k not in ("stream", "stream_options")} | {"model": self.model["name"]} | self.model.get("options", {})
        text = json.dumps(body, ensure_ascii=False)
        with self.lock:
            if self.used["calls"] >= self.model["calls"]:
                self.over += 1
                return 429, f"这次运行最多问 {self.model['calls']} 次模型，已经用完"
            self.used["calls"] += 1
            self.seen[text] += 1
            turn = self.seen[text]
        name = hashlib.sha256(json.dumps([self.model.get("url", DEEPSEEK), self.scope, turn, text]).encode()).hexdigest()
        try:
            reply, new = self.answers.get(name, lambda: self._ask(text))
        except Refused as error:
            return 400, f"模型服务拒绝了这次提问：{error}"
        except OSError as error:
            self.trouble = str(error)
            return 502, self.trouble
        usage = reply.get("usage") or {}
        one = {"input": usage.get("prompt_tokens", 0), "output": usage.get("completion_tokens", 0),
               "cached": usage.get("prompt_cache_hit_tokens")
               or (usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0}
        paid = price(self.model["prices"], one) if new and self.model.get("prices") else 0
        if paid:
            self.answers.pay(paid)
        with self.lock:
            self.used["reused"] += not new
            self.used["paid"] += paid
            for kind, count in one.items():
                self.used[kind] += count
        return 200, reply

    def _ask(self, text):
        self.answers.check()
        request = Request(self.model.get("url", DEEPSEEK).rstrip("/") + "/chat/completions", text.encode(),
                          {"Authorization": "Bearer " + self.key, "Content-Type": "application/json"})
        for wait in (*WAITS, None):
            try:
                with urlopen(request, timeout=120) as response:
                    reply = json.load(response)
                if not isinstance(reply, dict) or not reply.get("choices"):
                    raise ValueError("回答里没有 choices")
                return reply
            except urllib.error.HTTPError as error:
                said = f"HTTP {error.code} {error.read().decode(errors='replace')[:200]}"
                if error.code in (400, 413, 422):
                    raise Refused(said) from error
                if error.code in (401, 402, 403, 404):  # 密钥不对、余额不足，等也没用
                    raise OSError(f"模型服务不接受请求：{said}") from error
            except (OSError, ValueError, HTTPException) as error:
                said = str(error) or type(error).__name__
            if wait is None:
                raise OSError(f"模型服务一直没有正常回答：{said}")
            time.sleep(wait)


def _as_stream(reply, options):
    """把一次给全的回答写成流式的样子：先是内容，再是结束的原因。"""
    head = {"id": reply.get("id", "gate"), "object": "chat.completion.chunk", "created": reply.get("created", 0), "model": reply.get("model", "")}
    first, last = [], []
    for index, choice in enumerate(reply["choices"]):
        said = choice["message"] | {"tool_calls": [{"index": i} | call for i, call in enumerate(choice["message"].get("tool_calls") or [])]}
        first.append({"index": index, "delta": {k: v for k, v in said.items() if k != "tool_calls" or v}, "finish_reason": None})
        last.append({"index": index, "delta": {}, "finish_reason": choice.get("finish_reason", "stop")})
    parts = [head | {"choices": first}, head | {"choices": last}]
    if (options or {}).get("include_usage"):
        parts.append(head | {"choices": [], "usage": reply.get("usage")})
    return "".join(f"data: {part}\n\n" for part in [*(json.dumps(p, ensure_ascii=False) for p in parts), "[DONE]"]).encode()


# 在 Linux 的隔离环境里先运行这一段：在里面开一个端口，把提问原样转给外面的窗口，再启动真正的命令。
RELAY = """
import os, socket, subprocess, sys, threading
path, command = sys.argv[1], sys.argv[2:]
def copy(a, b):
    try:
        while data := a.recv(65536):
            b.sendall(data)
    except OSError:
        pass
    try:
        b.shutdown(socket.SHUT_WR)
    except OSError:
        pass
def serve(one):
    with one, socket.socket(socket.AF_UNIX) as two:
        two.connect(path)
        back = threading.Thread(target=copy, args=(two, one))
        back.start()
        copy(one, two)
        back.join()
def accept(server):
    while True:
        threading.Thread(target=serve, args=(server.accept()[0],), daemon=True).start()
server = socket.create_server(("127.0.0.1", 0), backlog=512)
threading.Thread(target=accept, args=(server,), daemon=True).start()
os.environ["OPENAI_BASE_URL"] = f"http://127.0.0.1:{server.getsockname()[1]}/v1"
sys.exit(subprocess.run(command).returncode)
"""
