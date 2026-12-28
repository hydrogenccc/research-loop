"""判断客户的一句话属于哪种意图。"""


def answer(text, labels, examples, ask):
    """labels 是全部意图名，examples 是 400 条 [提问, 意图]，ask(提示词) 返回模型的回答。返回一个意图名。"""
    reply = ask(f"Intents: {', '.join(labels)}\n\nWhich intent does this customer message belong to? "
                f"Reply with the intent name only.\n{text}")
    return reply.strip()
