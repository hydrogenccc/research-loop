"""判断客户的一句话属于哪种意图。"""

import csv
import re

with open("examples.csv", encoding="utf-8") as file:
    EXAMPLES = list(csv.DictReader(file))
LABELS = sorted({row["answer"] for row in EXAMPLES})

_WORD_RE = re.compile(r"[a-z0-9]+")

def _tokens(text):
    return set(_WORD_RE.findall(text.lower()))

_EXAMPLE_TOKENS = [(row["answer"], row["question"], _tokens(row["question"])) for row in EXAMPLES]


def _similar_examples(question, k=8):
    q_tokens = _tokens(question)
    scored = []
    for label, text, tokens in _EXAMPLE_TOKENS:
        if not q_tokens or not tokens:
            score = 0.0
        else:
            overlap = len(q_tokens & tokens)
            score = overlap / (len(q_tokens) + len(tokens) - overlap)
        scored.append((score, label, text))
    scored.sort(reverse=True)
    picked = []
    seen = set()
    for score, label, text in scored:
        if label in seen:
            continue
        seen.add(label)
        picked.append((label, text))
        if len(picked) >= k:
            break
    return picked


def answer(question, ask):
    """question 是客户的一句话，ask(提示词) 返回模型的回答。返回一个意图名。"""
    examples = _similar_examples(question, k=8)
    example_text = "\n".join(f"- {text} => {label}" for label, text in examples)
    prompt = (
        f"Intents: {', '.join(LABELS)}\n\n"
        f"Similar labeled examples:\n{example_text}\n\n"
        f"Which intent does this customer message belong to? "
        f"Reply with the intent name only.\n{question}"
    )
    return ask(prompt).strip()
