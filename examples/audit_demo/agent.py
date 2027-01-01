"""从答过的客户提问里，找出和新提问说的是同一件事的那一条。"""


import math
import re


_TOKEN_RE = re.compile(r"[a-z0-9]+")


def _tokenize(text):
    return _TOKEN_RE.findall(text.lower())


class Search:
    def __init__(self, history):
        """history 是答过的提问，一组英文句子。"""
        self.history = []
        for text in history:
            counts = {}
            for w in _tokenize(text):
                counts[w] = counts.get(w, 0) + 1
            self.history.append(counts)

    def _idf(self, query_words):
        n = len(self.history) + 1
        df = {}
        seen = set(query_words)
        for counts in self.history:
            for w in counts:
                if w in seen:
                    df[w] = df.get(w, 0) + 1
        idf = {}
        for w in seen:
            d = df.get(w, 0)
            idf[w] = math.log((n + 1.0) / (d + 1.0)) + 1.0
        return idf

    def find(self, question):
        """返回最像的那条在 history 里的位置，从 0 数起。"""
        q_counts = {}
        for w in _tokenize(question):
            q_counts[w] = q_counts.get(w, 0) + 1
        idf = self._idf(q_counts)
        q_norm = math.sqrt(sum((c * idf.get(w, 0.0)) ** 2 for w, c in q_counts.items()))
        if q_norm == 0.0:
            q_norm = 1.0
        scores = []
        for counts in self.history:
            dot = 0.0
            for w, c in q_counts.items():
                if w in counts:
                    dot += c * counts[w] * (idf.get(w, 0.0) ** 2)
            norm = math.sqrt(sum(
                (c * idf.get(w, 0.0)) ** 2
                for w, c in counts.items() if w in idf
            ))
            if norm == 0.0:
                scores.append(0.0)
            else:
                scores.append(dot / (q_norm * norm))
        return scores.index(max(scores))
