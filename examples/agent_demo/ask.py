"""给智能体用的提问函数。锁定不让改。"""

import json
import os
from urllib.request import Request, urlopen


def ask(prompt, **options):
    """问模型，返回回答的文字。prompt 是一句话或消息列表，options 可以写 temperature、max_tokens 等。"""
    messages = prompt if isinstance(prompt, list) else [{"role": "user", "content": prompt}]
    body = {"model": os.environ["OPENAI_MODEL"], "messages": messages, "temperature": 0, **options}
    request = Request(os.environ["OPENAI_BASE_URL"] + "/chat/completions", json.dumps(body).encode(),
                      {"Authorization": "Bearer " + os.environ["OPENAI_API_KEY"], "Content-Type": "application/json"})
    with urlopen(request, timeout=100) as response:
        return json.load(response)["choices"][0]["message"]["content"]
