"""隔离环境里的 Python 一启动就会先运行这个文件：代码里写死的服务商地址，自动改走外面留的小窗口。

真实项目常常直接写着 OpenAI(base_url="https://api.deepseek.com") 或 requests.post("https://…/search")。隔离环境不能联网，
历史上的提交又改不了，不改道就没法重考。所以在常用的几个 HTTP 库发请求的地方改地址，各家的 SDK 底下用的也是它们。
只改地址、带上口令；问哪个模型、问几次，由窗口检查。
"""

import functools
import importlib.util
import json
import os
import sys
from urllib.parse import urlsplit

TALKS = ("/chat/completions", "/responses", "/messages", "/embeddings", "/rerank", "/reranks")
TOKEN = os.environ.get("RESEARCH_LOOP_TOKEN", "")
TOOLS = json.loads(os.environ.get("RESEARCH_LOOP_TOOLS") or "{}")


def moved(url):
    """改道以后的地址。不归窗口管的返回 None，照旧连不上。"""
    gate = os.environ["OPENAI_BASE_URL"].removesuffix("/v1")
    if url.startswith(gate):
        return None
    for real, short in TOOLS.items():
        if url == real or url.startswith((real + "/", real + "?")):
            return gate + short + url[len(real):]
    path = urlsplit(url).path.rstrip("/")
    return next((f"{gate}/v1{talk}" for talk in TALKS if path.endswith(talk)), None)


def urllib_request(module):
    start = module.OpenerDirector.open

    @functools.wraps(start)
    def open_(self, fullurl, data=None, *args, **more):
        request = module.Request(fullurl, data) if isinstance(fullurl, str) else fullurl
        if new := moved(request.full_url):
            request.full_url = new
            request.add_header("X-Research-Loop", TOKEN)
        return start(self, request, None if isinstance(fullurl, str) else data, *args, **more)
    module.OpenerDirector.open = open_


def requests(module):
    start = module.Session.send

    @functools.wraps(start)
    def send(self, request, **more):
        if new := moved(request.url):
            request.url = new
            request.headers["X-Research-Loop"] = TOKEN
        return start(self, request, **more)
    module.Session.send = send


def httpx(module):  # httpx2 是它的新版，各家 SDK 从 2026 年起陆续换了过去
    def change(request):
        if new := moved(str(request.url)):
            request.url = module.URL(new)
            request.headers["Host"] = urlsplit(new).netloc
            request.headers["X-Research-Loop"] = TOKEN

    for kind in (module.Client, module.AsyncClient):
        start = kind.send
        if kind is module.Client:
            def send(self, request, *args, start=start, **more):
                change(request)
                return start(self, request, *args, **more)
        else:
            async def send(self, request, *args, start=start, **more):
                change(request)
                return await start(self, request, *args, **more)
        kind.send = functools.wraps(start)(send)


def aiohttp(module):
    start = module.ClientSession._request

    @functools.wraps(start)
    async def request(self, method, url, **more):
        if new := moved(str(self._build_url(url))):
            url, more["headers"] = new, dict(more.get("headers") or {}) | {"X-Research-Loop": TOKEN}
        return await start(self, method, url, **more)
    module.ClientSession._request = request


class Watch:
    """等代码真的用到这些库时才动手，用不到就不多花时间。"""

    def __init__(self, todo):
        self.todo = todo

    def find_spec(self, name, path=None, target=None):
        if name not in self.todo:
            return None
        change = self.todo.pop(name)  # 先拿掉，下面再找时就不会又找回这里
        spec = importlib.util.find_spec(name)
        if spec and spec.loader:
            load = spec.loader.exec_module

            def exec_module(module):
                load(module)
                change(module)
            spec.loader.exec_module = exec_module
        return spec


if "OPENAI_BASE_URL" in os.environ:
    sys.meta_path.insert(0, Watch({"urllib.request": urllib_request, "requests": requests, "httpx": httpx, "httpx2": httpx, "aiohttp": aiohttp}))
