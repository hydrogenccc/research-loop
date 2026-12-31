"""把一篇文章切成几段。"""

import re

MAX_TOKENS = 480          # 每段（含标题和重叠）的保守 token 上限，留出余量
CHARS_PER_TOKEN = 2.5     # 最保守的字符/token 比例（网址、菜单多的文章约 2.5）
MIN_CHARS = 200           # 太短的块并入下一块，避免信息量低的短段


def _budget(title):
    """正文部分可用的字符数预算（已扣除标题和标题后的换行）。"""
    title_len = len(title) + 1 if title else 0
    return max(100, int((MAX_TOKENS - title_len / CHARS_PER_TOKEN) * CHARS_PER_TOKEN))


def _units(text, size):
    """按段落、换行和句子边界把文本拆成小单元，避免从句子中间截断。"""
    out = []
    for block in re.split(r"\n+", text):
        block = block.strip()
        if not block:
            continue
        if len(block) <= size:
            out.append(block)
        else:
            # 句子边界：. ! ? ; 后面跟空白。
            pieces = re.split(r"(?<=[.!?;])\s+", block)
            buf = ""
            for p in pieces:
                # 单个句子本身超过预算时，按预算硬切，保证不会超 token 上限。
                while len(p) > size:
                    if buf:
                        out.append(buf)
                        buf = ""
                    out.append(p[:size])
                    p = p[size:]
                if buf and len(buf) + 1 + len(p) > size:
                    out.append(buf)
                    buf = p
                else:
                    buf = (buf + " " + p).strip() if buf else p
            if buf:
                out.append(buf)
    return out


def split(doc):
    text = doc["text"]
    title = doc.get("title", "")
    size = _budget(title)
    units = _units(text, size)
    parts = []
    buf = ""
    for unit in units:
        if buf and len(buf) + 1 + len(unit) > size:
            if len(buf) >= MIN_CHARS or not parts:
                parts.append(buf)
                # 保留上一块最后一个短句子作为重叠，帮助跨段上下文匹配。
                last = re.split(r"(?<=[.!?;])\s+", buf)
                overlap = last[-1] if len(last) > 1 and len(last[-1]) < size // 3 else ""
                buf = (overlap + " " + unit).strip() if overlap else unit
            else:
                # 太小就并入下一块，避免产生信息量很低的短段。
                buf = buf + "\n" + unit
        else:
            buf = (buf + "\n" + unit).strip() if buf else unit
    if buf:
        parts.append(buf)
    if not parts:
        # 极端情况（正文为空）也给出一段，仍受预算约束。
        parts = [text[:size]]
    return [title + "\n" + part if title else part for part in parts]
