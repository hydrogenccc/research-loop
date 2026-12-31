"""把一篇文章切成几段。"""

SIZE = 500  # 每段多少个字符


def split(doc):
    text = doc["text"]
    title = doc.get("title", "")
    parts = [text[i:i + SIZE] for i in range(0, len(text), SIZE)]
    return [title + "\n" + part for part in parts]
