"""算向量。走受控窗口时，地址、模型名和一次性口令都在环境变量里。"""

import json
import os
from base64 import b64decode
from urllib.request import Request, urlopen

import numpy as np


def embed(texts):
    """把一组文字变成向量，返回 numpy 数组，一行一个，长度都是 1。每 1000 段问一次。"""
    rows = []
    for i in range(0, len(texts), 1000):
        body = {"model": os.environ["OPENAI_EMBEDDING_MODEL"], "input": list(texts[i:i + 1000]), "encoding_format": "base64"}
        request = Request(os.environ["OPENAI_BASE_URL"] + "/embeddings", json.dumps(body).encode(),
                          {"Authorization": "Bearer " + os.environ["OPENAI_API_KEY"], "Content-Type": "application/json"})
        with urlopen(request, timeout=300) as response:
            rows += [np.frombuffer(b64decode(row["embedding"]), "<f4") for row in json.load(response)["data"]]
    found = np.array(rows)
    return found / np.linalg.norm(found, axis=1, keepdims=True)
