"""真实项目用的 SDK 和 HTTP 库，原样搬进隔离环境，也能问到窗口。

本仓库自己不用这些库，所以没装就跳过。要测的话：
uv run --locked --with openai --with anthropic --with requests --with aiohttp --with httpx python -m unittest discover -s tests -p test_sdk.py
"""

import importlib.util
import json
import unittest

from helpers import PLAN, Served
from test_gate import TASK

from research_loop import sandbox

NEEDED = ("openai", "anthropic", "requests", "aiohttp", "httpx")
# 地址照真实项目那样写死。每种写法把拿到的回答记下来
START = """
import asyncio, json, os, sys
HELLO = [{"role": "user", "content": "你好"}]
ROOM = {"type": "object", "properties": {"room": {"type": "string"}}}
said = {}
"""
OPENAI = START + """
from openai import AsyncOpenAI, OpenAI
home = {"base_url": "https://api.deepseek.com", "api_key": os.environ["FAKE_KEY"]}
client, later = OpenAI(**home), AsyncOpenAI(**home)
talk = {"model": "small", "messages": HELLO}
tools = [{"type": "function", "function": {"name": "look", "parameters": ROOM}}]
said["一次给全"] = client.chat.completions.create(**talk).choices[0].message.content
said["流式"] = "".join(part.choices[0].delta.content or "" for part in client.chat.completions.create(**talk, stream=True))
call = client.chat.completions.create(**talk, tools=tools).choices[0].message.tool_calls[0].function
said["函数调用"] = [call.name, json.loads(call.arguments)]
with client.chat.completions.stream(**talk, tools=tools) as stream:
    call = stream.get_final_completion().choices[0].message.tool_calls[0].function
said["流式的函数调用"] = [call.name, json.loads(call.arguments)]
async def main():
    said["异步"] = (await later.chat.completions.create(**talk)).choices[0].message.content
    said["异步流式"] = "".join([part.choices[0].delta.content or "" async for part in await later.chat.completions.create(**talk, stream=True)])
asyncio.run(main())
said["向量"] = client.embeddings.create(model="bge", input=["甲", "甲乙"]).data[1].embedding
open(sys.argv[2] + "/said.json", "w").write(json.dumps(said, ensure_ascii=False))
"""
RESPONSES = START + """
from openai import OpenAI
client = OpenAI(base_url="https://api.deepseek.com/v1", api_key=os.environ["FAKE_KEY"])
tools = [{"type": "function", "name": "look", "parameters": ROOM, "strict": False}]
said["一次给全"] = client.responses.create(model="small", input="你好").output_text
with client.responses.stream(model="small", input="你好") as stream:
    said["流式"] = stream.get_final_response().output_text
call = client.responses.create(model="small", input="你好", tools=tools).output[0]
said["函数调用"] = [call.name, json.loads(call.arguments)]
with client.responses.stream(model="small", input="你好", tools=tools) as stream:
    call = stream.get_final_response().output[0]
said["流式的函数调用"] = [call.name, json.loads(call.arguments)]
open(sys.argv[2] + "/said.json", "w").write(json.dumps(said, ensure_ascii=False))
"""
MESSAGES = START + """
from anthropic import Anthropic
client = Anthropic(base_url=os.environ["OPENAI_BASE_URL"].removesuffix("/v1"), api_key=os.environ["OPENAI_API_KEY"])
talk = {"model": "small", "messages": HELLO, "max_tokens": 9}
tools = [{"name": "look", "input_schema": ROOM}]
said["一次给全"] = client.messages.create(**talk).content[0].text
with client.messages.stream(**talk) as stream:
    said["流式"] = stream.get_final_message().content[0].text
call = client.messages.create(**talk, tools=tools).content[0]
said["函数调用"] = [call.name, call.input]
with client.messages.stream(**talk, tools=tools) as stream:
    call = stream.get_final_message().content[0]
said["流式的函数调用"] = [call.name, call.input]
open(sys.argv[2] + "/said.json", "w").write(json.dumps(said, ensure_ascii=False))
"""
LIBRARIES = START + """
import aiohttp, httpx, requests
url, head = "https://api.deepseek.com/chat/completions", {"Authorization": "Bearer " + os.environ["FAKE_KEY"]}
body = {"model": "small", "messages": HELLO}
read = lambda reply: reply["choices"][0]["message"]["content"]
said["requests"] = read(requests.post(url, json=body, headers=head).json())
with requests.Session() as session:
    session.headers.update(head)
    said["requests 会话"] = read(session.post(url, json=body).json())
    said["工具"] = session.get("SEARCH/v2/find", params={"q": "猫"}).json()["第几次"]
said["httpx"] = read(httpx.post(url, json=body, headers=head).json())
async def main():
    async with httpx.AsyncClient(base_url="https://api.deepseek.com", headers=head) as client:
        said["httpx 异步"] = read((await client.post("/chat/completions", json=body)).json())
    async with aiohttp.ClientSession("https://api.deepseek.com", headers=head) as session:
        async with session.post("/chat/completions", json=body) as reply:
            said["aiohttp"] = read(await reply.json())
asyncio.run(main())
try:
    requests.get("https://example.com", timeout=3)
    said["别的地址"] = "连上了"
except requests.RequestException:
    said["别的地址"] = "连不上"
open(sys.argv[2] + "/said.json", "w").write(json.dumps(said, ensure_ascii=False))
"""
LOOK = ["look", {"room": "客厅"}]


@unittest.skipUnless(sandbox.available() and all(map(importlib.util.find_spec, NEEDED)), "没有装齐要测的 SDK，或者这台电脑没有可用的隔离环境")
class SdkTest(Served):
    def heard(self, agent, **model):
        self.model |= {"calls": 20, "embedding": self.vectors} | model
        self.save("起点", {"task.py": TASK, "agent.py": agent.replace("SEARCH", self.url),
                         "plan.json": PLAN | {"batches": 3, "model": self.model, "tools": {"find": {"url": self.url + "/v2"}}, "timeout": 60}})
        self.start()
        row = self.once(isolated=True)
        self.assertEqual(row["status"], "ok", row.get("error"))
        return json.loads(row["sample"])

    def test_openai(self):
        self.assertEqual(self.heard(OPENAI), {"一次给全": "1", "流式": "2", "函数调用": LOOK, "流式的函数调用": LOOK, "异步": "5", "异步流式": "6", "向量": [2.0, 0.5]})
        self.assertFalse(any("stream" in body for body in self.asked("/chat/completions")))  # 问服务时一律一次问完，才能记下来共用
        self.assertEqual({one["key"] for one in self.upstream.asked}, {"Bearer real-key", "Bearer real-key-2"})  # 代码手里只有临时口令，窗口换成真的

    def test_openai_responses(self):
        self.assertEqual(self.heard(RESPONSES, api="responses"), {"一次给全": "1", "流式": "2", "函数调用": LOOK, "流式的函数调用": LOOK})

    def test_messages(self):
        self.assertEqual(self.heard(MESSAGES, api="messages"), {"一次给全": "1", "流式": "2", "函数调用": LOOK, "流式的函数调用": LOOK})

    def test_http_libraries(self):
        self.assertEqual(self.heard(LIBRARIES), {"requests": "1", "requests 会话": "2", "工具": 1, "httpx": "3", "httpx 异步": "4", "aiohttp": "5", "别的地址": "连不上"})


if __name__ == "__main__":
    unittest.main()
