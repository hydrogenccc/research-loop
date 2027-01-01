"""给隔离环境留的唯一一个小窗口：被检查的代码只能从这里问模型、用计划里写明的工具。

AI 写的代码不能联网。可要检查的东西本身是个智能体，它总得问模型，于是由外面的程序代问：密钥留在外面；
模型固定，换不了更强的；每次运行最多问几次是定好的；用了多少 token 都记下来。

几版代码答同一批题时，一模一样的提问只真的问一次，回答共用。这样版本之间的差别只来自改动本身，不来自模型两次回答不一样，也省钱。
同一次运行里重复问同一句话，仍然各问各的。向量按文字记，同一段文字只算一次；工具按整个请求记，每一版看到的外部世界都一样。

代码里写死的服务商地址也会改走这里，见 inside/sitecustomize.py。三种对话接口的差别在 formats.py。
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import socket
import socketserver
import threading
import time
from array import array
from base64 import b64decode, b64encode
from collections import Counter
from functools import cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit
from urllib.request import getproxies, proxy_bypass

import urllib3

from research_loop.formats import APIS, as_stream
from research_loop.services import (
    CHAT,
    DEEPSEEK,
    MESSAGES,
    RANKS,
    TALKS,
    VECTORS,
    address,
    key_for,
    key_name,
    price,
    services,
)
from research_loop.store import Refused

BIGGEST = 10_000_000  # 一次提问最多这么多字节。知识库常常一次送来几千段
WAITS = (1, 2, 4, 8, 16)  # 服务繁忙时隔几秒再问
TOOL_CALLS = 1000  # 一次运行里，每个工具最多用几次
LONGEST = 4096  # 没写最多答多长、也还没见过回答时，先按这么多 token 占住钱
FORWARD = ("anthropic-version", "anthropic-beta", "openai-beta")  # 会影响回答的请求头，照原样转过去


@cache
def _pool(proxy):
    """连接可以反复用，每次提问省下约 0.1 秒的握手。"""
    more = {"num_pools": 16, "maxsize": 64, "timeout": urllib3.Timeout(connect=15, read=300),
            "retries": urllib3.Retry(total=None, connect=0, read=0, status=0, other=0, redirect=5)}
    return urllib3.ProxyManager(proxy, **more) if proxy else urllib3.PoolManager(**more)


def _fetch(method, url, data, headers, who, read):
    """发一次请求。繁忙、断线就隔一会儿再试；read(状态码, 类型, 内容) 负责看回答，它抛 ValueError 表示回答不完整，也再试。"""
    parts = urlsplit(url)
    proxy = "" if proxy_bypass(parts.hostname) else getproxies().get(parts.scheme, "")
    for wait in (*WAITS, None):
        later = 0
        try:
            got = _pool(proxy).request(method, url, body=data, headers=headers)
            if got.status < 500 and got.status not in (408, 409, 425, 429):
                return read(got.status, got.headers.get("Content-Type", ""), got.data)
            said, later = f"HTTP {got.status} {got.data.decode(errors='replace')[:200]}", got.headers.get("Retry-After", "")
        except (urllib3.exceptions.HTTPError, ValueError) as error:
            said = str(error) or type(error).__name__
        if wait is None:
            raise OSError(f"{who}一直没有正常回答：{said}")
        time.sleep(max(wait, min(int(later), 60) if str(later).isdigit() else 0))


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

    def __init__(self, model, tools, store, purse, scope, unix=None):
        self.model, self.tools, self.store, self.purse, self.scope, self.services = model, tools, store, purse, scope, services(model)
        self.keys = {path: key_for(service) for path, service in self.services.items()}
        self.tool_keys = {name: key_for(tool) if tool.get("key") else "" for name, tool in tools.items()}
        self.token, self.lock, self.seen = secrets.token_urlsafe(24), threading.Lock(), Counter()
        # 前几项按代码问了多少算，不管是不是重复的；paid 是真花出去的钱，重复的提问不另花钱，其中 vectors 是算向量花的。ranks 和 tools 是重排、工具值多少钱
        self.used = {"calls": 0, "reused": 0, "input": 0, "cached": 0, "output": 0, "paid": 0, "vectors": 0, "ranks": 0, "tools": 0}
        self.trouble = None  # 服务本身出了故障。这时不能怪到代码头上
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
        keys = {key_name(one) for one in self.services.values()} | {tool.get("key", "") for tool in self.tools.values()}
        return ({name: self.token for name in keys - {""}}
                | {names[path]: one["name"] for path, one in self.services.items()}
                | ({} if self.unix else {"OPENAI_BASE_URL": f"http://127.0.0.1:{self.port}/v1"})
                | {"OPENAI_API_KEY": self.token, "NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1", "RESEARCH_LOOP_TOKEN": self.token,
                   "RESEARCH_LOOP_TALK": TALKS[self.model.get("api", "chat")],
                   "RESEARCH_LOOP_TOOLS": json.dumps({tool["url"].rstrip("/"): f"/tools/{name}" for name, tool in self.tools.items()})})

    def _handler(gate):
        class Handler(BaseHTTPRequestHandler):
            def answer(self):
                stream, path = None, self.path.partition("?")[0]
                try:
                    size = int(self.headers.get("Content-Length") or 0)
                    if not gate.allowed(self.headers):
                        status, reply = 401, "密钥不对"
                    elif size > BIGGEST:
                        status, reply = 413, f"一次提问不能超过 {BIGGEST} 字节"
                    elif path.startswith("/tools/"):
                        status, kind, data = gate.use(self.command, self.path, self.rfile.read(size), self.headers)
                        return self.send(status, kind, data)
                    elif self.command != "POST" or not (use := gate.find(path)):
                        status, reply = 404, f"这个窗口不支持 {self.command} {path[:100].removeprefix('/v1')}。能用的是三种对话接口 {'、'.join(APIS)}，和 {VECTORS}、{RANKS}"
                    else:
                        body = json.loads(self.rfile.read(size))
                        status, reply = use(body, self.headers)
                        if status == 200 and body.get("stream"):
                            stream = as_stream(next(one for one in APIS if path.endswith(one)), reply, body.get("stream_options"))
                except (ValueError, AttributeError, TypeError, KeyError) as error:
                    status, reply = 400, f"提问的格式不对：{error}"
                if isinstance(reply, str):
                    gate.refused = gate.refused or reply
                    reply = {"type": "error", "error": {"message": reply, "type": "gate"}}
                self.send(status, "text/event-stream" if stream else "application/json", stream or json.dumps(reply, ensure_ascii=False).encode())

            do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = answer

            def send(self, status, kind, data):
                self.send_response(status)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *_):
                pass

        return Handler

    def allowed(self, headers):
        """三种写法都认：改道时加上的，和两类服务各自的。"""
        said = (headers.get("X-Research-Loop"), headers.get("Authorization", "").removeprefix("Bearer "), headers.get("x-api-key"))
        return any(hmac.compare_digest((one or "").encode(), self.token.encode()) for one in said)

    def find(self, path):
        for talk in APIS:
            if path.endswith(talk):
                return lambda body, headers: self.talk(talk, body, headers)
        return self.embed if path.endswith(VECTORS) else self.rerank if path.endswith((RANKS, RANKS + "s")) else None

    def talk(self, path, body, headers):
        """对话，返回 (状态码, 回答或出错说明)。"""
        if CHAT not in self.services:
            return 404, "计划里没有写对话模型。要问它，就在 model 里写上 name"
        if body.get("model", self.model["name"]) != self.model["name"]:
            return 403, f"这次固定用 {self.model['name']}，不能换成 {body['model']}"
        api, more = APIS[path], {name: headers[name] for name in FORWARD if headers.get(name)}
        body = {k: v for k, v in body.items() if k not in ("stream", "stream_options")} | {"model": self.model["name"]} | self.model.get("options", {})
        # 最外层的字段谁先谁后没有区别，排好了才认得出是同一个提问。里面的不能排：格式要求里先写理由还是先写答案，模型答的就不一样
        text = json.dumps(dict(sorted(body.items())), ensure_ascii=False)
        with self.lock:
            if self.used["calls"] >= self.model["calls"]:
                self.over += 1
                return 429, f"这次运行最多问 {self.model['calls']} 次模型，已经用完"
            self.used["calls"] += 1
            self.seen[path, text] += 1
            turn = self.seen[path, text]

        def ask():
            with self.purse.hold(self._dearest(api, body, text)):
                reply = self._ask(path, text, api.wanted, more)
                self.purse.pay(price(self.model.get("prices"), api.usage(reply)))
                return reply
        name = _name(address(self.model, path), more, self.scope, turn, text)
        found, new = self._recall(name, ask)
        if isinstance(found, tuple):
            return found
        one, prices = api.usage(found), self.model.get("prices")
        with self.lock:
            self.purse.longest = max(getattr(self.purse, "longest", 0), one["output"])
            self.blank += api.blank(found)
            self.used["reused"] += not new
            self.used["paid"] += price(prices, one) if new else 0
            for kind, count in one.items():
                self.used[kind] += count
        return 200, found

    def _dearest(self, api, body, text):
        """这一次最多可能花多少。输入按一个字一个 token 往多里估；没写最多答多长，就按见过最长的两倍估。"""
        if not (prices := self.model.get("prices")):
            return 0
        longest = next((body[name] for name in api.longest if isinstance(body.get(name), int)), 2 * getattr(self.purse, "longest", 0) or LONGEST)
        return (len(text) * prices["input"] + longest * body.get("n", 1) * prices["output"]) / 1e6

    def _recall(self, name, ask):
        """返回 (回答, 是不是这次新问的)。问不成时，回答换成 (状态码, 出错说明)。"""
        try:
            return self.store.recall(name, ask)
        except Refused as error:
            return (400, f"模型服务拒绝了这次提问：{error}"), False
        except OSError as error:
            self.trouble = str(error)
            return (502, self.trouble), False

    def embed(self, body, _):
        """算向量，返回 (状态码, 回答或出错说明)。不限次数：同一段文字只付一次钱，花费另有上限。"""
        if not (service := self.services.get(VECTORS)):
            return 404, "计划里没有写向量模型。在 model 里加上 embedding 就能用"
        if body.get("model", service["name"]) != service["name"]:
            return 403, f"这次算向量固定用 {service['name']}，不能换成 {body['model']}"
        if not (texts := body.get("input")):
            return 400, "input 是空的，没有要算的文字"
        if not isinstance(texts, list) or isinstance(texts[0], int):  # 只有一段，有的库会先把它切成 token 编号
            texts = [texts]
        rest = {k: v for k, v in body.items() if k not in ("input", "encoding_format", "user")} | {"model": service["name"]} | service.get("options", {})
        names = [_name(service["url"], rest, text) for text in texts]
        try:
            found, _ = self.store.recall_many(dict(zip(names, texts)), lambda wanted: self._embed(rest, wanted))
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
        most = getattr(self.store, "batch", 256)
        names, fits = list(wanted), len(wanted) <= most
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
            self.store.batch = min(getattr(self.store, "batch", 256), half)

    def _embed_once(self, rest, wanted):
        sizes, each = [len(str(text)) + 1 for text in wanted.values()], self.services[VECTORS].get("price", 0) / 1e6
        body = json.dumps(rest | {"input": list(wanted.values()), "encoding_format": "float"}, ensure_ascii=False)
        with self.purse.hold(sum(sizes) * each):
            reply = self._ask(VECTORS, body, "data")
            rows = sorted(reply["data"], key=lambda row: row.get("index", 0))
            if len(rows) != len(wanted):
                raise OSError(f"向量服务收到 {len(wanted)} 段文字，只返回了 {len(rows)} 个向量")
            usage = reply.get("usage") or {}
            tokens = usage.get("prompt_tokens") or usage.get("total_tokens") or 0
            self.purse.pay(tokens * each)
        with self.lock:
            self.used["paid"] += tokens * each
            self.used["vectors"] += tokens * each
        # 服务只说一共多少 token，按长短分摊到每一段
        return {name: {"vector": _packed(row["embedding"]), "tokens": tokens * size / sum(sizes)} for name, row, size in zip(wanted, rows, sizes)}

    def rerank(self, body, _):
        """给一组文字打分，看哪段和提问最相关，返回 (状态码, 回答或出错说明)。

        有的模型给一段打分时会看同一批里的其他段，所以按整个请求记，不拆成一段一段。一模一样的请求只付一次钱。
        """
        if not (service := self.services.get(RANKS)):
            return 404, "计划里没有写重排模型。在 model 里加上 rerank 就能用"
        if body.get("model", service["name"]) != service["name"]:
            return 403, f"这次重排固定用 {service['name']}，不能换成 {body['model']}"
        if not body.get("query") or not body.get("documents"):
            return 400, "重排要有 query 和 documents，都不能是空的"
        text, each = json.dumps(dict(sorted((body | {"model": service["name"]} | service.get("options", {})).items())), ensure_ascii=False), service.get("price", 0) / 1e6

        def ask():
            with self.purse.hold(_rank_tokens({}, body) * each):
                reply = self._ask(RANKS, text, "results")
                self.purse.pay(_rank_tokens(reply, body) * each)
                return reply
        found, new = self._recall(_name(address(service, RANKS), text), ask)
        if isinstance(found, tuple):
            return found
        worth = _rank_tokens(found, body) * each
        with self.lock:
            self.used["ranks"] += worth
            self.used["paid"] += worth if new else 0
        return 200, found

    def _ask(self, path, text, wanted, more=None):
        """真的去问一次模型服务。wanted 是回答里必须有的那一项。"""
        place = path if path in self.services else CHAT
        key = {} if not self.keys[place] else {"x-api-key": self.keys[place]} if path == MESSAGES else {"Authorization": "Bearer " + self.keys[place]}

        def read(status, _, data):
            said = f"HTTP {status} {data.decode(errors='replace')[:200]}"
            if status in (400, 413, 422):
                raise Refused(said)
            if status != 200:  # 密钥不对、余额不足、地址写错，等也没用
                raise OSError(f"模型服务不接受请求：{said}")
            reply = json.loads(data)
            if not isinstance(reply, dict) or not reply.get(wanted):
                raise ValueError(f"回答里没有 {wanted}")
            return reply
        return _fetch("POST", address(self.services[place], path), text.encode(), key | {"Content-Type": "application/json"} | (more or {}), "模型服务", read)

    def use(self, method, path, data, headers):
        """用一次工具，返回 (状态码, 类型, 内容)。

        同样的请求只真的发一次，录下来给每一版用，所以搜索结果不会因为早一分钟晚一分钟而不同。只适合查询：会改动外部数据的，
        第二版就看不到自己改的结果了，所以只放行 GET 和 POST。
        """
        name, _, rest = path.removeprefix("/tools/").partition("/")
        bare, mark, query = name.partition("?")
        tool, rest = self.tools.get(bare), mark + query + ("/" + rest if rest else "")

        def no(status, why):
            self.refused = self.refused or why
            return status, "application/json", json.dumps({"error": {"message": why, "type": "gate"}}, ensure_ascii=False).encode()
        if not tool:
            return no(404, f"计划的 tools 里没有 {bare}")
        if method not in ("GET", "POST"):
            return no(405, f"{method} 会改动外部的数据，录下来重放没有意义。tools 只支持 GET 和 POST")
        with self.lock:
            self.seen["tool", bare] += 1
            if self.seen["tool", bare] > tool.get("calls", TOOL_CALLS):
                return no(429, f"这次运行最多用 {tool.get('calls', TOOL_CALLS)} 次 {bare}，已经用完")
        # 代码手里只有临时口令。它写在请求头、地址还是正文里都行，出门前换成真的密钥；记下来的请求里两样都没有
        token, key, cost = self.token.encode(), self.tool_keys[bare].encode(), tool.get("price", 0)
        sent = {k: v for k, v in headers.items() if k.lower() not in ("host", "content-length", "connection", "accept-encoding", "transfer-encoding", "x-research-loop")
                and (key or self.token not in v)}

        def ask():
            with self.purse.hold(cost):
                def read(status, kind, got):
                    if status in (401, 402) or status == 403 and key:
                        raise OSError(f"工具 {bare} 不接受请求：HTTP {status} {got.decode(errors='replace')[:200]}")
                    return {"status": status, "kind": kind, "data": b64encode(got).decode()}
                reply = _fetch(method, (tool["url"].rstrip("/") + rest).replace(self.token, key.decode()), data.replace(token, key) or None,
                               {k: v.replace(self.token, key.decode()) for k, v in sent.items()}, f"工具 {bare} ", read)
                self.purse.pay(cost)
                return reply
        found, new = self._recall(_name("tool", tool["url"], method, rest.replace(self.token, "{key}"), b64encode(data.replace(token, b"{key}")).decode()), ask)
        if isinstance(found, tuple):
            return no(*found)
        with self.lock:
            self.used["tools"] += cost
            self.used["paid"] += cost if new else 0
        return found["status"], found["kind"] or "application/octet-stream", b64decode(found["data"])


def _name(*parts):
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False).encode()).hexdigest()


def _rank_tokens(reply, body):
    """重排用了多少 token，各家写的地方不一样。都没写就按一个字一个 token 往多里估，花费才不会超过上限。"""
    used = reply.get("usage") or reply.get("tokens") or (reply.get("meta") or {}).get("tokens") or {}
    return (used.get("total_tokens") or used.get("prompt_tokens") or used.get("input_tokens")
            or sum(len(str(body["query"])) + len(str(one)) for one in body["documents"]))


def _packed(vector):
    """存成 base64，每个数 4 字节，比写成小数省一半多的地方。有的服务直接就给这种。"""
    return vector if isinstance(vector, str) else b64encode(array("f", vector).tobytes()).decode()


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

__all__ = ["DEEPSEEK", "RELAY", "Gate"]
