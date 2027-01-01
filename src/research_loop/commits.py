"""从 Git 里取出每个提交的代码，比较两版。只读，不会改动用户的仓库。"""

from __future__ import annotations

import difflib
import re
import subprocess
from functools import partial
from pathlib import Path, PurePosixPath

from research_loop import AuditError
from research_loop.source import follow, mentioned


def here(folder, name):
    """文件夹里这个文件现在的内容。没有，或者不在这个文件夹里，就返回 None。"""
    path = (Path(folder) / name).resolve()
    if not path.is_relative_to(folder) or not path.is_file():
        return None
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError as error:
        raise AuditError(f"{name} 不是 UTF-8 编码的文本文件") from error


class History:
    """一串提交里，每一版有哪些文件、内容是什么。文件名都相对于计划所在的文件夹。"""

    def __init__(self, folder, span):
        self.folder, self.texts = str(folder), {}
        first, dots, last = span.partition("..")
        if not first or not dots or span.startswith("-") or last.startswith((".", "-")):
            raise AuditError("提交范围要写成 起点..终点，例如 main..HEAD。起点是改动之前的那个提交")
        self.root = Path(self.git("rev-parse", "--show-toplevel", why="读不到 Git 仓库。还没建的话，先运行 git init，把改之前的代码提交一次，改完再提交").strip())
        self.first, self.last = self.commit(first), self.commit(last or "HEAD")
        # 起点取两边分叉的地方：分叉以后主分支自己的改动，不该算到这些提交头上。
        base = subprocess.run(["git", "-C", self.folder, "merge-base", self.first, self.last], capture_output=True, text=True).stdout
        self.first = base[:12] or self.first
        self.start, self.end, between = self.tree(self.first), self.tree(self.last), f"{self.first}..{self.last}"
        self.touched = set(self.git("log", "--first-parent", "-m", "--name-only", "--relative", "-z", "--format=", between).split("\0")) - {""}
        log = self.git("log", "--reverse", "--first-parent", "--format=%h%x00%s", between)
        self.commits = [line.split("\0") for line in log.split("\n") if line]

    def git(self, *args, why="Git 出错"):
        done = subprocess.run(["git", "-C", self.folder, *args], capture_output=True)
        if done.returncode:
            raise AuditError(f"{why}。Git 的原话：{done.stderr.decode(errors='replace').strip()[-300:]}")
        return done.stdout.decode(errors="replace")

    def commit(self, name):
        """这个名字指的是哪个提交。"""
        branches = "、".join(self.git("branch", "--format=%(refname:short)").split("\n")[:10]).strip("、") or "一个也没有"
        return self.git("rev-parse", "--verify", "--short=12", f"{name}^{{commit}}", why=f"找不到 {name}，看看是不是写错了。本机的分支：{branches}").strip()

    def tree(self, commit):
        """这个提交里的 {文件名: 内容的编号}。只要普通文件，不跟着链接走。"""
        lines = [line.partition("\t") for line in self.git("ls-tree", "-r", "-z", commit).split("\0") if line.startswith("100")]
        return {name: about.split()[2] for about, _, name in lines}

    def data(self, blob):
        return subprocess.run(["git", "-C", self.folder, "cat-file", "blob", blob], capture_output=True, check=True).stdout

    def text(self, blob):
        """不是文本文件时返回 None。"""
        if blob not in self.texts:
            try:
                self.texts[blob] = self.data(blob).decode()
            except UnicodeDecodeError:
                self.texts[blob] = None
        return self.texts[blob]

    def only_here(self, name):
        """哪个提交里都没有，只在用户的文件夹里，比如刚写的适配文件。"""
        return name not in self.start and name not in self.touched

    def reader(self, tree):
        """读这一版里的文件。哪个提交里都没有的，每一版都用文件夹里现在的。"""
        return lambda name: self.text(tree[name]) if name in tree else here(self.folder, name) if self.only_here(name) else None

    def rewritten(self, names):
        """这些文件里，被这串提交改过、而文件夹里放着的又不是改动之前那一版的。"""
        return [name for name in names if name in self.touched and name in self.start
                and Path(self.folder, name).is_file() and Path(self.folder, name).read_bytes() != self.data(self.start[name])]


def check_exam(plan, history):
    """考卷要用改动之前的，不然等于让考生自己改卷子。返回要提醒用户的话。

    出题、打分的程序一律用文件夹里现在的。所以这些提交要是改过它，文件夹里又正好是改过的那一版，就停下来。
    原来就有的打分程序，现在会引用到提交里新加的模块，也算改过：放一个 csv.py，就能冒充标准库的那个。
    GitHub 上检查 PR 时，文件夹里是主分支的那一版，改了也不算数，只提醒一声。
    """
    names, read = [plan.file, *plan.exam], partial(here, plan.folder)
    added = [name for name in names if name in history.touched and name not in history.start]
    used = follow([name for name in plan.exam if name.endswith(".py") and name in history.start], read)
    if bad := history.rewritten(names) + [name for name in added if name in used]:
        raise AuditError(f"这些提交动过 {some(bad)}，它负责出题或打分，你的文件夹里放着的正是动过的那一版。这样等于让考生自己改卷子。"
                         f"请先回到改动之前，再跑一次：\n  git -C {plan.folder} switch --detach {history.first}\n"
                         f"  research-loop audit {plan.folder / plan.file} {history.first}..{history.last}")
    said = []
    if changed := [name for name in names if name in history.touched and name in history.start]:
        said.append(f"注意：这些提交还改了 {some(changed)}。它负责出题或打分，改了也不算数，用的是改动之前的。")
    if added:
        said.append(f"注意：{some(added)} 是这些提交里新加的，它负责出题或打分。请确认是你自己写的，不是 AI 顺手加的。")
    if data := [name for name in _named(history.touched - set(names), {name: read(name) for name in plan.exam if name.endswith(".py")})
                if not _under(name, plan.editable)]:
        said.append(f"注意：出题或打分的程序里提到了 {some(data)}，这些提交改过它。它要是题目或答案，请先换回改动之前的。")
    table = [name for name in plan.sealed if not name.endswith(".py") and name in history.end]
    if table:
        said.append(f"注意：{some(table)} 也在仓库里，请确认写这些提交的 AI 没见过它。见过的话，分数会偏高，要换一张它没见过的表。")
    return said


def read_commits(plan, history):
    """取出改过代码的提交，返回 (改动之前的文件, 每个提交)。提交的 files 只写这一步改了的，见 apply。

    算进来的文件：editable 里写的、代码引用到的本地模块、提交改过而代码里又提到的（比如提示词）。提交里新建和删掉的都算。
    """
    if not history.commits:
        raise AuditError("这个范围里一个提交也没有。两头是不是写反了？改动之前的要写在前面。要是 AI 改完还没有提交，就先提交")
    sealed, editable = set(plan.sealed), plan.editable

    def needed(tree):
        read = history.reader(tree)
        own = [name for name in (*tree, *editable) if _under(name, editable)]
        found = follow([*own, *plan.entry, *plan.given],
                       lambda name: here(plan.folder, name) if name in plan.given else None if name in sealed else read(name))
        return found.keys() | _named(history.touched & tree.keys(), found)

    # 先汇总所有版本用到的文件，再逐版取内容：某一版不再引用一个文件，不等于把它删了
    names = sorted(set().union(needed(history.start), *(needed(history.tree(name)) for name, _ in history.commits)) - sealed - plan.given.keys())

    def files(tree):
        read = history.reader(tree)
        out = {name: read(name) for name in names}
        if broken := [name for name in tree if _under(name, editable) and name not in sealed and out.get(name) is None]:
            raise AuditError(f"{broken[0]} 不是文本文件，不能放在 editable 里")
        return {name: text for name, text in out.items() if text is not None}

    before = original = files(history.start)
    if not history.start.keys() & original.keys() or not all(name in original or name in sealed or name in plan.given for name in plan.entry):
        raise AuditError(f"{history.first} 里没有 {'、'.join(editable)}。起点要选改动之前、能运行的那个提交")
    if missing := [place for place in editable if not any(_under(name, [place]) for name in names)]:
        raise AuditError(f"找不到 {'、'.join(missing)}，你的文件夹和这些提交里都没有")
    commits = []
    for name, title in history.commits:
        after = files(history.tree(name))
        if change := {n: after.get(n) for n in before.keys() | after.keys() if before.get(n) != after.get(n)}:
            commits.append({"id": name, "title": title[:300], "files": change})
        before = after
    if not commits:
        raise AuditError(f"{history.first}..{history.last} 里没有提交改过 {some(original)}")
    return original, commits


def apply(files, change):
    """改完以后的全部文件。change 里写 None 的是删掉的。"""
    return {name: text for name, text in (files | change).items() if text is not None}


def describe(plan, history, original, commits):
    """开始前告诉用户：哪些文件算进来了，哪些没有。"""
    names, said = set(original).union(*(c["files"] for c in commits)), []
    changed = {name for name in history.touched if history.start.get(name) != history.end.get(name)}
    if fixed := changed & plan.given.keys():
        said.append(f"注意：这些提交还改了 {some(fixed)}。它写在 readable 里，所以每一版都用你文件夹里现在的。想把它的改动也算进来，就从 readable 里去掉。")
    if others := changed - names - plan.exam.keys() - plan.given.keys() - {plan.file}:
        said.append(f"注意：这些提交还改了 {some(others)}，代码里没有提到，没有算进来。其实要用到的话，写进 editable 再跑一次。")
    if loose := [name for name in history.git("diff", "--name-only", "--relative", "-z", "HEAD", "--", *names).split("\0") if name]:
        said.append(f"注意：{some(loose)} 有改了还没提交的内容，没有算进来。想一起查，就先提交。")
    if mine := {name for name in names if history.only_here(name)}:
        said.append(f"{some(mine)} 不在这些提交里，每一版都用你文件夹里现在的。")
    return [*said, f"要重考 {len(commits)} 个提交，算进来的文件：{some(names)}。你的仓库不会被改动。"]


def _named(names, files):
    """names 里的文件，有哪些在代码里提到过，比如提示词。Python 文件看引用就知道，不算在内。"""
    said = mentioned(files)
    return {name for name in names if not name.endswith(".py") and said & {*PurePosixPath(name).parts}}


def _under(name, places):
    return any(name == place or name.startswith(place + "/") for place in places)


def some(names):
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


def added_lines(old, new):
    """比 old 多写了几行。改一行算一行。"""
    return sum(line.startswith("+") and not line.startswith("+++ ") for line in diff_text(old, new).splitlines())
