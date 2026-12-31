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
        # 为每篇文章保存标题向量和文章 id，用于标题级相似度评分。
        self.doc_ids = [doc["id"] for doc in docs]
        self.title_store = Store([doc.get("title") or doc["text"][:200] for doc in docs])

    def find(self, question):
        """返回最可能的那篇文章的 id。"""
        sim = self.store.scores(question)
        short = _short_query(question)
        if short is not None:
            sim = 0.5 * sim + 0.5 * self.store.scores(short)

        # 标题级相似度：把提问与每篇文章标题的余弦相似度映射到其所属段。
        title_sims = self.title_store.scores(question)
        title_by_id = {doc_id: float(s) for doc_id, s in zip(self.doc_ids, title_sims)}
        doc_title_sim = np.array([title_by_id[o] for o in self.owners])

        combined = 0.7 * sim + 0.3 * doc_title_sim
        return self.owners[int(np.argmax(combined))]
