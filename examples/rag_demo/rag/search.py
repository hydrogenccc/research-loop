"""从知识库里找出能回答提问的那篇文章。"""

import re

import numpy as np

from rag.chunk import split
from rag.store import Store


_META = {
    "how", "can", "i", "do", "does", "my", "a", "an", "the", "to", "on", "in",
    "of", "for", "and", "or", "is", "are", "be", "with", "using", "use", "set",
    "up", "about", "from", "by", "as", "it", "this", "that", "what", "where",
    "when", "which", "why", "you", "your", "me", "we", "our", "have", "has",
    "get", "make", "create", "add", "change", "view", "check", "provide",
}


def _short_query(question):
    words = re.findall(r"[A-Za-z0-9_]+", question)
    kept = [w for w in words if w.lower() not in _META]
    if not kept:
        return None
    # 保留原大小写，强调产品名/功能词等实体词
    return " ".join(kept)


class Search:
    def __init__(self, docs):
        """docs 是整个知识库，每篇有 id、title、text。"""
        parts = [(doc["id"], part) for doc in docs for part in split(doc)]
        self.owners = [owner for owner, _ in parts]
        self.store = Store([part for _, part in parts])

    def find(self, question):
        """返回最可能的那篇文章的 id。"""
        sim = self.store.scores(question)
        short = _short_query(question)
        if short is not None:
            sim = 0.5 * sim + 0.5 * self.store.scores(short)
        return self.owners[int(np.argmax(sim))]
