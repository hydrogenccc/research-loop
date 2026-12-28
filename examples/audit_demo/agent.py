"""从答过的客户提问里，找出和新提问说的是同一件事的那一条。"""

import math
import re


class Search:
    def __init__(self, history):
        """history 是答过的提问，一组英文句子。"""
        self.history = [self._words(text) for text in history]
        n = len(self.history)
        df = {}
        for words in self.history:
            for w in words:
                df[w] = df.get(w, 0) + 1
        self.idf = {w: math.log((n + 1.0) / (c + 1.0)) + 1.0 for w, c in df.items()}
        self.history_norm = [self._norm(words) for words in self.history]

    @staticmethod
    def _words(text):
        return set(re.findall(r"[a-z0-9']+", text.lower()))

    def _norm(self, words):
        total = 0.0
        for w in words:
            v = self.idf.get(w, 1.0)
            total += v * v
        return math.sqrt(total) if total else 0.0

    def find(self, question):
        """返回最像的那条在 history 里的位置，从 0 数起。"""
        words = self._words(question)
        qnorm = self._norm(words)
        if not words or qnorm == 0.0:
            return 0
        scores = []
        for other, onorm in zip(self.history, self.history_norm):
            if onorm == 0.0:
                scores.append(0.0)
                continue
            shared = words & other
            dot = 0.0
            for w in shared:
                v = self.idf.get(w, 1.0)
                dot += v * v
            scores.append(dot / (qnorm * onorm))
        return scores.index(max(scores))
