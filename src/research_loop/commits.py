"""从 Git 里取出每个提交的代码，比较两版、去掉其中一步。只读，不会改动用户的仓库。"""

from __future__ import annotations

import difflib
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from research_loop.study import StudyError


def _git(plan, *args):
    done = subprocess.run(["git", "-C", plan["folder"], *args], capture_output=True)
    if done.returncode:
        raise StudyError(f"Git 出错：{done.stderr.decode(errors='replace').strip()[-300:]}")
    return done.stdout


def _ends(plan, span):
    """起点取两边分叉的地方：分叉以后主分支自己的改动，不该算到这些提交头上。"""
    first, _, last = span.partition("..")
    if not first or span.startswith("-") or last.startswith((".", "-")):
        raise StudyError("提交范围要写成 起点..终点，例如 main..HEAD。起点是改动之前的那个提交")
    last = last or "HEAD"
    base = subprocess.run(["git", "-C", plan["folder"], "merge-base", first, last], capture_output=True, text=True).stdout
    return base[:12] or first, last


def left_out(plan, span):
    """提交里也改过、但不在 editable 里的文件。它们一律用现在文件夹里的，不算进来。"""
    names = _git(plan, "diff", "--name-only", "--relative", "-z", *_ends(plan, span)).decode(errors="replace").split("\0")
    return [n for n in names if n and not any(n == one or n.startswith(one + "/") for one in plan["editable"])]


def may_have_seen(plan, span):
    """题目表也在这些提交所在的仓库里，写提交的 AI 就可能看过答案。"""
    return bool(plan.get("questions")) and subprocess.run(
        ["git", "-C", plan["folder"], "cat-file", "-e", f"{_ends(plan, span)[1]}:./{plan['questions']}"], capture_output=True).returncode == 0


def read_commits(plan, span):
    """取出 span（如 main..agent）里改过 editable 的提交，返回 (起点的文件, 每个提交)。

    只有 editable 按提交取，包括新建和删掉的。出题、打分和其他文件一律用现在文件夹里的，所以提交里改了打分程序也没有用。
    """
    first, last = _ends(plan, span)
    paths, texts = [f"./{name}" for name in plan["editable"]], {}

    def files(commit):
        out = {}
        for line in filter(None, _git(plan, "ls-tree", "-r", "-z", commit, "--", *paths).decode().split("\0")):
            about, name = line.split("\t", 1)
            mode, _, blob = about.split()
            if mode.startswith("100"):  # 只要普通文件，不跟着链接走
                try:
                    texts[blob] = texts.get(blob) or _git(plan, "cat-file", "blob", blob).decode()
                except UnicodeDecodeError as error:
                    raise StudyError(f"{commit} 里的 {name} 不是文本文件，不能放在 editable 里") from error
                out[name] = texts[blob]
        return out

    log = _git(plan, "log", "--reverse", "--first-parent", "--format=%h%x00%s", f"{first}..{last}", "--", *paths).decode(errors="replace")
    before = original = files(first)
    if not original:
        raise StudyError(f"{first} 里没有 {'、'.join(plan['editable'])}。起点要选改动之前、能运行的那个提交")
    commits = []
    for line in log.splitlines():
        name, _, title = line.partition("\0")
        after = files(name)
        if after != before:
            commits.append({"id": name, "title": title[:300], "files": after})
        before = after
    if not commits:
        raise StudyError(f"{span} 里没有提交改过 {'、'.join(plan['editable'])}")
    return original, commits


def diff_text(old, new):
    """可以直接用 git apply 的改动。"""
    out = []
    for name in sorted(old.keys() | new.keys()):
        if old.get(name) != new.get(name):
            for line in difflib.unified_diff(old.get(name, "").splitlines(True), new.get(name, "").splitlines(True),
                                             f"a/{name}" if name in old else "/dev/null", f"b/{name}" if name in new else "/dev/null"):
                out.append(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n")
    return "".join(out)


def undo(files, new, old):
    """从 files 里去掉 old 到 new 的这一步。和后面的改动缠在一起、去不干净时返回 None。"""
    out = dict(files)
    with TemporaryDirectory() as directory:
        paths = [Path(directory, name) for name in ("now", "new", "old")]
        for name in new.keys() | old.keys():
            versions = files.get(name), new.get(name), old.get(name)
            if versions[1] == versions[2]:
                continue
            if None in versions:  # 这一步新建或删掉了整个文件：后来没再动过，才能直接还原
                if versions[0] != versions[1]:
                    return None
                out.pop(name, None)
                out |= {name: old[name]} if name in old else {}
                continue
            for path, text in zip(paths, versions):
                path.write_text(text, encoding="utf-8")
            done = subprocess.run(["git", "merge-file", "-p", *paths], capture_output=True, text=True)
            if done.returncode:
                return None
            out[name] = done.stdout
            if name.endswith(".py"):
                try:
                    compile(out[name], name, "exec")
                except SyntaxError:
                    return None
    return out
