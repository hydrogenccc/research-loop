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
        self.idf = {w: math.log(1.0 + (n - c + 0.5) / (c + 0.5)) for w, c in df.items()}

        self.history_lengths = [len(words) for words in self.history]
        self.avg_length = sum(self.history_lengths) / n if n else 0.0

        self.history_bigrams = [self._bigrams(text) for text in history]
        bdf = {}
        for bigrams in self.history_bigrams:
            for b in bigrams:
                bdf[b] = bdf.get(b, 0) + 1
        self.bigram_idf = {
            b: math.log(1.0 + (n - c + 0.5) / (c + 0.5)) for b, c in bdf.items()
        }

        self.history_bigram_norm = [self._bigram_norm(bg) for bg in self.history_bigrams]

    @staticmethod
    def _tokens(text):
        return re.findall(r"[a-z0-9']+", text.lower())

    @classmethod
    def _words(cls, text):
        return set(cls._tokens(text))

    @classmethod
    def _bigrams(cls, text):
        tokens = cls._tokens(text)
        return {(tokens[i], tokens[i + 1]) for i in range(len(tokens) - 1)}

    def _bigram_norm(self, bigrams):
        total = 0.0
        for b in bigrams:
            v = self.bigram_idf.get(b, 1.0)
            total += v * v
        return math.sqrt(total) if total else 0.0

    def find(self, question):
        """返回最像的那条在 history 里的位置，从 0 数起。"""
        words = self._words(question)
        if not words:
            return 0
        qbigrams = self._bigrams(question)
        qbnorm = self._bigram_norm(qbigrams)
        scores = []
        for other, length, obigrams, obnorm in zip(
            self.history, self.history_lengths, self.history_bigrams, self.history_bigram_norm
        ):
            if not other:
                scores.append(0.0)
                continue
            dl = length / self.avg_length if self.avg_length else 1.0
            norm_denom = 1.0 - 0.75 + 0.75 * dl
            score = 0.0
            for w in words & other:
                v = self.idf.get(w, 1.0)
                score += v
            score /= norm_denom
            if qbigrams and obigrams and qbnorm > 0.0 and obnorm > 0.0:
                bshared = qbigrams & obigrams
                if bshared:
                    bdot = 0.0
                    for b in bshared:
                        v = self.bigram_idf.get(b, 1.0)
                        bdot += v * v
                    score += 0.5 * bdot / (qbnorm * obnorm) * 5.0
            scores.append(score)
        return scores.index(max(scores))
