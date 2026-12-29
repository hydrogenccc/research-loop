"""存下每一段的向量，找出和提问最像的一段。"""

import numpy as np
from embed import embed


class Store:
    def __init__(self, texts):
        self.vectors = embed(texts)

    def nearest(self, question):
        """返回最像的那一段的位置，从 0 数起。"""
        return int(np.argmax(self.vectors @ embed([question])[0]))
