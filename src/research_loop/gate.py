"""给隔离环境留一个只能问模型的小窗口。

智能体写的代码不能联网。可要改进的东西本身是个智能体时，它总得问模型，于是由外面的程序代问：
密钥留在外面；模型固定，换不了更强的；每次运行最多问几次是定好的；用了多少 token 都记下来。

几版代码答同一批题时，一模一样的提问只真的问一次，回答共用。这样版本之间的差别只来自改动本身，
不来自模型两次回答不一样，也省钱。同一次运行里重复问同一句话，仍然各问各的。

算向量也走这个窗口，可以和对话用两家服务。知识库每次运行都要重新载入，所以同一段文字在整个实验里只算一次。

窗口说的是 OpenAI 的格式。用 openai 库写的智能体不用改代码，写死了服务商的地址也会改走窗口，见 inside/sitecustomize.py。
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
from array import array
from base64 import b64decode, b64encode
from collections import Counter
from concurrent.futures import Future
from http.client import HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.request import Request, urlopen

from dotenv import dotenv_values

DEEPSEEK = "https://api.deepseek.com"
CHAT, VECTORS, RANKS = "/chat/completions", "/embeddings", "/rerank"
BIGGEST = 10_000_000  # 一次提问最多这么多字节。知识库常常一次送来几千段
WAITS = (1, 2, 4, 8, 16)  # 服务繁忙时隔几秒再问


class Refused(Exception):
    """模型服务说这次提问本身有问题，算代码的错。"""


def services(model):
    """计划里的 model 用到哪几家服务，按 {接口: 服务} 返回。向量和重排模型没写地址，就和对话用同一家。"""
    found = {CHAT: model} if "name" in model else {}
    for path, kind in ((VECTORS, "embedding"), (RANKS, "rerank")):
        if kind in model:
            found[path] = {name: model[name] for name in ("url", "key") if name in model} | model[kind]
    return found


def _address(service, path):
    """计划里的地址写到接口名前面为止。重排接口的结尾各家不一样，有的是 /reranks，所以也可以写全。"""
    url = service.get("url", DEEPSEEK).rstrip("/")
    return url if url.endswith((RANKS, RANKS + "s")) else url + path


def key_name(service):
    """密钥叫什么。用的是别家服务、又没写 key，就不带密钥：本机的模型服务用不着，也免得把 DeepSeek 的发给别人。"""
    return service.get("key") or ("DEEPSEEK_API_KEY" if service.get("url", DEEPSEEK).startswith(DEEPSEEK) else "")


def key_for(service):
    """密钥先从 RESEARCH_MODEL_ENV 指向的文件里找，再从环境变量里找。"""
    name, path = key_name(service), os.environ.get("RESEARCH_MODEL_ENV", "")
    if not name:
        return ""
    found = (dotenv_values(path, interpolate=False).get(name) if Path(path).is_file() else None) or os.environ.get(name)
    if not found:
        raise OSError(f"没有找到密钥 {name}。把它设成环境变量，或者填进 .env 再把 RESEARCH_MODEL_ENV 指向它")
    return found


def price(prices, used):
    """这些 token 一共多少钱，加上重排花的。单价是每百万 token 的。"""
    return ((used["input"] - used["cached"]) * prices["input"] + used["cached"] * prices["cached"]
            + used["output"] * prices["output"]) / 1e6 + used.get("ranks", 0)


def money(amount):
    return f"{amount:.3g}" if amount < 1000 else f"{amount:.0f}"


class Answers:
    """问过的提问和回答，还有花了多少钱。中断后接着跑，已经付过钱的不再问。

    study 是哪次实验在花钱，most 是它最多能花多少。同时在跑的几次运行共用一本账。
    """

    def __init__(self, path=":memory:", study="", most=math.inf):
        self.lock, self.asking, self.study, self.most = threading.Lock(), {}, study, most
        self.batch = 256  # 向量服务一次最多收几段，被拒绝了才往下调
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
        """返回 (回答, 是不是这次新问的)。"""
        found, new = self.get_many({name: None}, lambda _: [{name: ask()}])
        return found[name], name in new

    def get_many(self, wanted, ask):
        """wanted 是 {编号: 提问}，返回 ({编号: 回答}, 这次新问的编号)。

        存着的直接用；几处同时要同一个回答时，只有一处真的去问，别处等它；剩下的交给 ask，它问好一批就交回一批 {编号: 回答}。
        """
        found, mine, waiting = {}, {}, {}
        with self.lock:
            for name, question in wanted.items():
                if row := self.db.execute("SELECT reply FROM answers WHERE id = ?", (name,)).fetchone():
                    found[name] = json.loads(row[0])
                elif name in self.asking:
                    waiting[name] = self.asking[name]
                else:
                    mine[name], self.asking[name] = question, Future()
        try:
            for part in ask(mine) if mine else ():
                with self.lock, self.db:  # 同一个文件夹里可能同时跑着两次实验，另一次先存了就用它的
                    self.db.executemany("INSERT OR IGNORE INTO answers VALUES (?, ?)",
                                        [(name, json.dumps(reply, ensure_ascii=False)) for name, reply in part.items()])
                for name, reply in part.items():
                    self.asking[name].set_result(reply)
                found |= part
        except BaseException as error:
            for name in mine:
                if not self.asking[name].done():
                    self.asking[name].set_exception(error)  # 失败的不留，下次重新问
            raise
        finally:
            with self.lock:
                for name in mine:
                    del self.asking[name]
        again = {}
        for name, future in waiting.items():
            try:
                found[name] = future.result()
            except Refused:  # 那边可能是被别的文字连累的，不能算到这边头上，自己再问一次
                again[name] = wanted[name]
        more, new = self.get_many(again, ask) if again else ({}, set())
        return found | more, new | mine.keys()


class _Server(ThreadingHTTPServer):
    request_queue_size = 512  # 智能体会同时问很多题。默认只排 5 个，多出来的会被断开，像是它答错了
    daemon_threads = True


class _Unix(_Server):
    """Linux 的隔离环境有自己的网络，够不着外面的端口，只能走文件。"""
    address_family = getattr(socket, "AF_UNIX", None)

    def server_bind(self):
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = "gate", 0


def _rank_tokens(reply, body):
    """重排用了多少 token，各家写的地方不一样。都没写就按一个字一个 token 往多里估，花费才不会超过上限。"""
    used = reply.get("usage") or reply.get("tokens") or (reply.get("meta") or {}).get("tokens") or {}
    return (used.get("total_tokens") or used.get("prompt_tokens") or used.get("input_tokens")
            or sum(len(str(body["query"])) + len(str(one)) for one in body["documents"]))


class Gate:
    """一次运行用一个窗口。scope 相同的几次运行，同样的提问共用回答。"""

    def __init__(self, model, answers, scope, unix=None):
        self.model, self.answers, self.scope, self.services = model, answers, scope, services(model)
        self.keys = {path: key_for(service) for path, service in self.services.items()}
        self.token, self.lock, self.seen = secrets.token_urlsafe(24), threading.Lock(), Counter()
        # 前几项按代码问了多少算，不管是不是重复的；paid 是真花出去的钱，重复的提问不另花钱，其中 vectors 是算向量花的。ranks 是重排值多少钱
        self.used = {"calls": 0, "reused": 0, "input": 0, "cached": 0, "output": 0, "paid": 0, "vectors": 0, "ranks": 0}
        self.trouble = None  # 模型服务本身出了故障。这时不能怪到代码头上
        self.over = 0  # 次数用完以后又问了几次
        self.blank = 0  # 有几次回答是空的：思考把长度上限用光了，还没开口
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
        """代码靠这些连上窗口。原来放密钥的变量也有，里面换成了临时口令，所以照着变量名取密钥的代码不用改。"""
        names = {CHAT: "OPENAI_MODEL", VECTORS: "OPENAI_EMBEDDING_MODEL", RANKS: "OPENAI_RERANK_MODEL"}
        return ({key_name(one): self.token for one in self.services.values() if key_name(one)}
                | {names[path]: one["name"] for path, one in self.services.items()}
                | ({} if self.unix else {"OPENAI_BASE_URL": f"http://127.0.0.1:{self.port}/v1"})
                | {"OPENAI_API_KEY": self.token, "NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"})

    def _handler(gate):
        kinds = {CHAT: gate.answer, VECTORS: gate.embed, RANKS: gate.rerank, RANKS + "s": gate.rerank}

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = {}
                try:
                    size = int(self.headers.get("Content-Length") or 0)
                    if not hmac.compare_digest(self.headers.get("Authorization", ""), "Bearer " + gate.token):
                        status, reply = 401, "密钥不对"
                    elif not (use := next((one for path, one in kinds.items() if self.path.endswith(path)), None)):
                        status, reply = 404, f"这个窗口只支持 {CHAT}、{VECTORS} 和 {RANKS}，不支持 {self.path[:100].removeprefix('/v1')}"
                    elif not 0 < size <= BIGGEST:
                        status, reply = 413, f"一次提问不能超过 {BIGGEST} 字节"
                    else:
                        body = json.loads(self.rfile.read(size))
                        status, reply = use(body)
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
        if CHAT not in self.services:
            return 404, "计划里只写了向量模型。要问对话模型，就在 model 里写上 name"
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
            reply, new = self.answers.get(name, lambda: self._ask(CHAT, text, "choices"))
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
        said = [choice.get("message") or {} for choice in reply["choices"] if choice.get("finish_reason") == "length"]
        with self.lock:
            self.blank += any(not one.get("content") and not one.get("tool_calls") for one in said)
            self.used["reused"] += not new
            self.used["paid"] += paid
            for kind, count in one.items():
                self.used[kind] += count
        return 200, reply

    def embed(self, body):
        """算向量，返回 (状态码, 回答或出错说明)。不限次数：同一段文字只付一次钱，花费另有上限。"""
        if not (service := self.services.get(VECTORS)):
            return 404, "计划里没有写向量模型。在 model 里加上 embedding 就能用"
        if body.get("model", service["name"]) != service["name"]:
            return 403, f"这次实验算向量固定用 {service['name']}，不能换成 {body['model']}"
        if not (texts := body.get("input")):
            return 400, "input 是空的，没有要算的文字"
        if not isinstance(texts, list) or isinstance(texts[0], int):  # 只有一段，有的库会先把它切成 token 编号
            texts = [texts]
        rest = {k: v for k, v in body.items() if k not in ("input", "encoding_format", "user")} | {"model": service["name"]} | service.get("options", {})
        names = [hashlib.sha256(json.dumps([service["url"], rest, text], sort_keys=True).encode()).hexdigest() for text in texts]
        try:
            found, _ = self.answers.get_many(dict(zip(names, texts)), lambda wanted: self._embed(rest, wanted))
        except Refused as error:
            return 400, f"模型服务拒绝了这次提问：{error}"
        except OSError as error:
            self.trouble = str(error)
            return 502, self.trouble
        shown = (lambda text: text) if body.get("encoding_format") == "base64" else lambda text: array("f", b64decode(text)).tolist()
        tokens = round(sum(found[name]["tokens"] for name in names))
        return 200, {"object": "list", "model": service["name"], "usage": {"prompt_tokens": tokens, "total_tokens": tokens},
                     "data": [{"object": "embedding", "index": i, "embedding": shown(found[name]["vector"])} for i, name in enumerate(names)]}

    def _embed(self, rest, wanted):
        """分批去算，算好一批交回一批。各家一次收几段差很多，从 10 段到 2048 段都有：被拒绝就对半分开再试，试出来的数一直用。"""
        names, fits = list(wanted), len(wanted) <= self.answers.batch
        if fits:
            try:
                yield self._embed_once(rest, wanted)
                return
            except Refused as error:
                if len(names) == 1:
                    raise Refused(f"{error}。这段文字的开头是 {str(wanted[names[0]])[:60]!r}") from error
        half = (len(names) + 1) // 2
        for part in (names[:half], names[half:]):
            yield from self._embed(rest, {name: wanted[name] for name in part})
        if fits:  # 对半分开就都行，说明是嫌多，不是哪段文字有问题
            self.answers.batch = min(self.answers.batch, half)

    def _embed_once(self, rest, wanted):
        body = json.dumps(rest | {"input": list(wanted.values()), "encoding_format": "float"}, ensure_ascii=False)
        reply = self._ask(VECTORS, body, "data")
        rows = sorted(reply["data"], key=lambda row: row.get("index", 0))
        if len(rows) != len(wanted):
            raise OSError(f"向量服务收到 {len(wanted)} 段文字，只返回了 {len(rows)} 个向量")
        usage = reply.get("usage") or {}
        tokens = usage.get("prompt_tokens") or usage.get("total_tokens") or 0
        if paid := tokens * self.services[VECTORS].get("price", 0) / 1e6:
            self.answers.pay(paid)
            with self.lock:
                self.used["paid"] += paid
                self.used["vectors"] += paid
        sizes = [len(str(text)) + 1 for text in wanted.values()]  # 服务只说一共多少 token，按长短分摊到每一段
        return {name: {"vector": _packed(row["embedding"]), "tokens": tokens * size / sum(sizes)} for name, row, size in zip(wanted, rows, sizes)}

    def rerank(self, body):
        """给一组文字打分，看哪段和提问最相关，返回 (状态码, 回答或出错说明)。

        有的模型给一段打分时会看同一批里的其他段，所以按整个请求记，不拆成一段一段。一模一样的请求只付一次钱。
        """
        if not (service := self.services.get(RANKS)):
            return 404, "计划里没有写重排模型。在 model 里加上 rerank 就能用"
        if body.get("model", service["name"]) != service["name"]:
            return 403, f"这次实验重排固定用 {service['name']}，不能换成 {body['model']}"
        if not body.get("query") or not body.get("documents"):
            return 400, "重排要有 query 和 documents，都不能是空的"
        text = json.dumps(body | {"model": service["name"]} | service.get("options", {}), ensure_ascii=False, sort_keys=True)
        name = hashlib.sha256(json.dumps([_address(service, RANKS), text]).encode()).hexdigest()
        try:
            reply, new = self.answers.get(name, lambda: self._ask(RANKS, text, "results"))
        except Refused as error:
            return 400, f"模型服务拒绝了这次提问：{error}"
        except OSError as error:
            self.trouble = str(error)
            return 502, self.trouble
        worth = _rank_tokens(reply, body) * service.get("price", 0) / 1e6
        if new and worth:
            self.answers.pay(worth)
        with self.lock:
            self.used["ranks"] += worth
            self.used["paid"] += worth if new else 0
        return 200, reply

    def _ask(self, path, text, wanted):
        """真的去问一次服务。wanted 是回答里必须有的那一项。"""
        self.answers.check()
        head = {"Authorization": "Bearer " + self.keys[path]} if self.keys[path] else {}
        request = Request(_address(self.services[path], path), text.encode(), head | {"Content-Type": "application/json"})
        for wait in (*WAITS, None):
            try:
                with urlopen(request, timeout=120) as response:
                    reply = json.load(response)
                if not isinstance(reply, dict) or not reply.get(wanted):
                    raise ValueError(f"回答里没有 {wanted}")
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


def _packed(vector):
    """存成 base64，每个数 4 字节，比写成小数省一半多的地方。有的服务直接就给这种。"""
    return vector if isinstance(vector, str) else b64encode(array("f", vector).tobytes()).decode()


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
