"""把复验结果写成一张 Markdown 表，给 GitHub 的运行摘要和 PR 评论用。"""

import re
from html import escape

LIMIT = 60_000  # GitHub 的评论最长 65536 个字符
NOTE = ("<sub>由 [Research Loop](https://github.com/hydrogenccc/research-loop) 生成。真有用：换没见过的题，仍然明显更好。"
        "看不出：分不清是变好还是碰巧，不等于没用。</sub>")


def as_markdown(view, found, lines):
    """found 是每个提交的复验结果，还没有复验的是 None；lines 是完整的文字报告。"""
    said = [one.split("：", 1) if one else ("还没有复验", "") for one in found]
    words = [word for word, _ in said]
    rows = ["| | 提交 | 换新题重考的结果 |", "|---|---|---|"]
    for item, (word, rest) in zip(view["ideas"], said, strict=True):
        told = [f"**{word}**" if word == "真有用" else word, *filter(None, _plain(rest).replace("），", "）<br>", 1).split("<br>"))]
        rows.append(f"| {item['index'] + 1} | `{item['commit']}` {_plain(item['idea'])} | {'<br>'.join(told)} |")
    parts = [f"### {len(said)} 个提交：" + "，".join(f"{words.count(word)} 个{word}" for word in dict.fromkeys(words)),
             _plain(view["plan"]["goal"]), "\n".join(rows)]
    if view["conclusion"]:
        parts.append(_plain(view["conclusion"]["text"]))
    folds = [_fold("完整报告，最后是取出精简版的命令", "\n".join(lines))]
    if view["lean"]:
        folds.append(_fold("精简版的补丁，存成 lean.patch", view["lean"]["diff"], "diff"))
    short = [*parts, "内容太长，这里放不全。在本机运行同一条 audit 命令，可以看到完整报告、取出精简版。"]
    while folds and len("\n\n".join([*parts, *folds, NOTE])) > LIMIT:  # 先不放补丁，再不放完整报告
        folds.pop()
        parts = short
    return "\n\n".join([*parts, *folds, NOTE]) + "\n"


def _plain(text):
    """提交标题是别人写的：不让它改变排版、插入网页代码，也不让它 @ 到人。"""
    return escape(re.sub(r"([\\`*_\[\]|~#])", r"\\\1", " ".join(text.split())), quote=False).replace("@", "@\u200b")


def _fold(title, text, kind=""):
    fence = "~" * max(6, 1 + max(map(len, re.findall("~+", text)), default=0))  # 比里面最长的一串还长，里面的内容才关不掉它
    return f"<details><summary>{title}</summary>\n\n{fence}{kind}\n{text.rstrip()}\n{fence}\n\n</details>"
