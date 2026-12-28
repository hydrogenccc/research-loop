"""从答过的客户提问里，找出和新提问说的是同一件事的那一条。"""


class Search:
    def __init__(self, history):
        """history 是答过的提问，一组英文句子。"""
        self.history = [set(text.split()) for text in history]

    def find(self, question):
        """返回最像的那条在 history 里的位置，从 0 数起。"""
        words = set(question.split())
        scores = [len(words & other) for other in self.history]
        return scores.index(max(scores))
