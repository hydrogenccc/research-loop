"""从 Git 里取出每个提交的代码，比较两版、去掉其中一步。只读，不会改动用户的仓库。"""

from __future__ import annotations

import difflib
import re
import subprocess
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory

from research_loop.source import follow, mentioned
from research_loop.study import StudyError


def here(folder, name):
    """文件夹里这个文件现在的内容。没有，或者不在这个文件夹里，就返回 None。"""
    path = (Path(folder) / name).resolve()
    if not path.is_relative_to(folder) or not path.is_file():
        return None
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError as error:
        raise StudyError(f"{name} 不是 UTF-8 编码的文本文件") from error


class History:
    """一串提交里，每一版有哪些文件、内容是什么。文件名都相对于计划所在的文件夹。"""

    def __init__(self, folder, span):
        self.folder, self.texts = folder, {}
        first, _, last = span.partition("..")
        if not first or span.startswith("-") or last.startswith((".", "-")):
            raise StudyError("提交范围要写成 起点..终点，例如 main..HEAD。起点是改动之前的那个提交")
        self.last = last or "HEAD"
        # 起点取两边分叉的地方：分叉以后主分支自己的改动，不该算到这些提交头上。
        base = subprocess.run(["git", "-C", folder, "merge-base", first, self.last], capture_output=True, text=True).stdout
        self.first = base[:12] or first
        self.start, between = self.tree(self.first), f"{self.first}..{self.last}"
        self.touched = set(self.git("log", "--first-parent", "-m", "--name-only", "--relative", "-z", "--format=", between).split("\0")) - {""}
        log = self.git("log", "--reverse", "--first-parent", "--format=%h%x00%s", between)
        self.commits = [line.split("\0") for line in log.split("\n") if line]

    def git(self, *args):
        done = subprocess.run(["git", "-C", self.folder, *args], capture_output=True)
        if done.returncode:
            raise StudyError(f"Git 出错：{done.stderr.decode(errors='replace').strip()[-300:]}")
        return done.stdout.decode(errors="replace")

    def tree(self, commit):
        """这个提交里的 {文件名: 内容的编号}。只要普通文件，不跟着链接走。"""
        lines = [line.partition("\t") for line in self.git("ls-tree", "-r", "-z", commit).split("\0") if line.startswith("100")]
        return {name: about.split()[2] for about, _, name in lines}

    def text(self, blob):
        """不是文本文件时返回 None。"""
        if blob not in self.texts:
            data = subprocess.run(["git", "-C", self.folder, "cat-file", "blob", blob], capture_output=True, check=True).stdout
            try:
                self.texts[blob] = data.decode()
            except UnicodeDecodeError:
                self.texts[blob] = None
        return self.texts[blob]

    def only_here(self, name):
        """哪个提交里都没有，只在用户的文件夹里，比如刚写的适配文件。"""
        return name not in self.start and name not in self.touched

    def reader(self, tree):
        """读这一版里的文件。哪个提交里都没有的，每一版都用文件夹里现在的。"""
        return lambda name: self.text(tree[name]) if name in tree else here(self.folder, name) if self.only_here(name) else None


def read_commits(plan, span):
    """取出 span（如 main..agent）里改过代码的提交，返回 (起点的文件, 每个提交)。提交的 files 只写这一步改了的，见 apply。

    算进来的文件：editable 里写的、代码引用到的本地模块、提交改过而代码里又提到的（比如提示词）。提交里新建和删掉的都算。
    出题、打分的程序和 readable 一律用文件夹里现在的，所以提交里改了打分程序也没有用。
    """
    history, locked, editable = History(plan["folder"], span), plan["locked"].keys(), plan["editable"]

    def needed(tree):
        read = history.reader(tree)
        own = [name for name in (*tree, *editable) if _under(name, editable)]
        found = follow([*own, *plan["entry"], *plan["readable"]],
                       lambda name: here(plan["folder"], name) if name in plan["readable"] else None if name in locked else read(name))
        said = mentioned(found)
        return found.keys() | {name for name in history.touched & tree.keys()
                               if not name.endswith(".py") and said & {*PurePosixPath(name).parts}}

    # 先汇总所有版本用到的文件，再逐版取内容：某一版不再引用一个文件，不等于把它删了
    names = sorted(set().union(needed(history.start), *(needed(history.tree(name)) for name, _ in history.commits)) - locked)

    def files(tree):
        read = history.reader(tree)
        out = {name: read(name) for name in names}
        if broken := [name for name in tree if _under(name, editable) and name not in locked and out[name] is None]:
            raise StudyError(f"{broken[0]} 不是文本文件，不能放在 editable 里")
        return {name: text for name, text in out.items() if text is not None}

    before = original = files(history.start)
    if not history.start.keys() & original.keys() or not all(name in original or name in locked for name in plan["entry"]):
        raise StudyError(f"{history.first} 里没有 {'、'.join(editable)}。起点要选改动之前、能运行的那个提交")
    if missing := [place for place in editable if not any(_under(name, [place]) for name in names)]:
        raise StudyError(f"找不到 {'、'.join(missing)}，你的文件夹和这些提交里都没有")
    commits = []
    for name, title in history.commits:
        after = files(history.tree(name))
        if change := {n: after.get(n) for n in before.keys() | after.keys() if before.get(n) != after.get(n)}:
            commits.append({"id": name, "title": title[:300], "files": change})
        before = after
    if not commits:
        raise StudyError(f"{span} 里没有提交改过 {_some(original)}")
    return original, commits


def apply(files, change):
    """改完以后的全部文件。change 里写 None 的是删掉的。"""
    return {name: text for name, text in (files | change).items() if text is not None}


def describe(plan, span, original, commits):
    """开始前告诉用户：哪些文件算进来了，哪些没有。"""
    history, names, locked = History(plan["folder"], span), set(original).union(*(c["files"] for c in commits)), plan["locked"].keys()
    end, said = history.tree(history.last), []
    changed = {name for name in history.touched if history.start.get(name) != end.get(name)}
    if fixed := changed & set(plan["readable"]):
        said.append(f"注意：这些提交还改了 {_some(fixed)}。它写在 readable 里，所以每一版都用你文件夹里现在的。想把它的改动也算进来，就从 readable 里去掉。")
    if fixed := changed & locked - set(plan["readable"]):
        said.append(f"注意：这些提交还改了 {_some(fixed)}。它负责出题或打分，一律用你文件夹里现在的，不算进来。")
    if others := changed - names - locked:
        said.append(f"注意：这些提交还改了 {_some(others)}，代码里没有提到，没有算进来。其实要用到的话，写进 editable 再跑一次。")
    if mine := {name for name in names if history.only_here(name)}:
        said.append(f"{_some(mine)} 不在这些提交里，每一版都用你文件夹里现在的。")
    if plan["questions"] and subprocess.run(["git", "-C", plan["folder"], "cat-file", "-e", f"{history.last}:./{plan['questions']}"],
                                            capture_output=True).returncode == 0:
        said.append(f"注意：{plan['questions']} 也在仓库里，写这些提交的 AI 可能见过答案。最好换一张它没见过的表。")
    return [*said, f"逐个复验 {len(commits)} 个提交，算进来的文件：{_some(names)}。你的仓库不会被改动。"]


def _under(name, places):
    return any(name == place or name.startswith(place + "/") for place in places)


def _some(names):
    return "、".join(sorted(names)[:5]) + (f" 等 {len(names)} 个文件" if len(names) > 5 else "")


def diff_text(old, new):
    """可以直接用 git apply 的改动。"""
    out = []

    def lines(files, name):  # 不能用 splitlines：它在换页符这类字符处也断行，补丁就用不了
        return re.findall(r".*\n|.+$", files.get(name, ""))
    for name in sorted(old.keys() | new.keys()):
        if old.get(name) != new.get(name):
            for line in difflib.unified_diff(lines(old, name), lines(new, name),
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
