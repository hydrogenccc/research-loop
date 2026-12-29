"""从知识库里找出能回答提问的那篇文章。"""

from rag.chunk import split
from rag.store import Store


class Search:
    def __init__(self, docs):
        """docs 是整个知识库，每篇有 id、title、text。"""
        parts = [(doc["id"], part) for doc in docs for part in split(doc)]
        self.owners = [owner for owner, _ in parts]
        self.store = Store([part for _, part in parts])

    def find(self, question):
        """返回最可能的那篇文章的 id。"""
        return self.owners[self.store.nearest(question)]
