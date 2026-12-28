"""判断客户的一句话属于哪种意图。"""

import csv

with open("examples.csv", encoding="utf-8") as file:
    EXAMPLES = list(csv.DictReader(file))
LABELS = sorted({row["answer"] for row in EXAMPLES})


def answer(question, ask):
    """question 是客户的一句话，ask(提示词) 返回模型的回答。返回一个意图名。"""
    return ask(f"Intents: {', '.join(LABELS)}\n\nWhich intent does this customer message belong to? "
               f"Reply with the intent name only.\n{question}").strip()
