"""存在 .research-loop/ 里的记录：跑过的结果、问过的回答、花了多少钱、同一批题考过几次。

结果按内容存：同一版代码、同一批题，不管是上次中断前跑的，还是这个 PR 前几次推送时跑的，都不再跑第二遍。
所以断了就把同一条命令再跑一次；新加一个提交，也只跑新加的那一版。
"""

from __future__ import annotations

import json
import math
import re
import sqlite3
import threading
from concurrent.futures import Future
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

SCHEMA = 1  # 表的样子改了就加一，旧文件会提示删掉，不会读错
MARK = "research-loop-history"
TABLES = """
CREATE TABLE IF NOT EXISTS runs (id TEXT PRIMARY KEY, row TEXT NOT NULL, at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS answers (id TEXT PRIMARY KEY, reply TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS spent (audit TEXT NOT NULL, money REAL NOT NULL, at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS verdicts (id TEXT PRIMARY KEY, found TEXT NOT NULL, at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS audits (id TEXT PRIMARY KEY, attempt INTEGER NOT NULL, at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS used (question TEXT NOT NULL, audit TEXT NOT NULL, PRIMARY KEY (question, audit)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS begun (audit TEXT PRIMARY KEY, runs INTEGER NOT NULL);
"""


class Refused(Exception):
    """对方说这次请求本身有问题，算代码的错。"""


def money(amount):
    return f"{amount:.3g}" if amount < 1000 else f"{amount:.0f}"


class Store:
    def __init__(self, path=":memory:"):
        if str(path) != ":memory:":
            path = Path(path)
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.parent.name == ".research-loop":  # 放在用户的仓库里，但不出现在 git status 里
                path.with_name(".gitignore").write_text("*\n", encoding="utf-8")
        self.path, self.lock, self.asking = path, threading.RLock(), {}
        self.db = sqlite3.connect(path, timeout=30, check_same_thread=False)
        self.db.execute("PRAGMA journal_mode=WAL")  # 两个终端同时用同一份记录时，读的不用等写的
        self.db.execute("PRAGMA synchronous=NORMAL")
        found = self.db.execute("PRAGMA user_version").fetchone()[0]
        if found not in (0, SCHEMA):
            raise OSError(f"{path} 是别的版本的 research-loop 留下的，这一版读不了。删掉它再跑，以前的结果要重新跑一遍")
        with self.lock, self.db:
            self.db.executescript(TABLES + f"PRAGMA user_version={SCHEMA};")

    def close(self):
        self.db.close()

    def _one(self, query, *values):
        with self.lock:
            return self.db.execute(query, values).fetchone()

    def _write(self, query, *values):
        with self.lock, self.db:
            self.db.execute(query, values)

    # ---------- 跑过的结果和下过的结论 ----------

    def begin(self, audit):
        """这次检查第一次开跑时，已经存着多少条结果。中断后再跑，返回的还是当时的数。"""
        self._write("INSERT OR IGNORE INTO begun SELECT ?, COALESCE(MAX(rowid), 0) FROM runs", audit)
        return self._one("SELECT runs FROM begun WHERE audit = ?", audit)[0]

    def run(self, name, until=math.inf):
        """until 是只看最早存的这么多条。"""
        row = self._one("SELECT row FROM runs WHERE id = ? AND rowid <= ?", name, until)
        return json.loads(row[0]) if row else None

    def keep_run(self, name, row):
        self._write("INSERT OR IGNORE INTO runs VALUES (?, ?, ?)", name, json.dumps(row, ensure_ascii=False), _now())

    def verdict(self, name):
        row = self._one("SELECT found FROM verdicts WHERE id = ?", name)
        return json.loads(row[0]) if row else None

    def keep_verdict(self, name, found):
        self._write("INSERT OR IGNORE INTO verdicts VALUES (?, ?, ?)", name, json.dumps(found, ensure_ascii=False), _now())

    def attempt(self, audit, questions):
        """这是第几次拿这些题来考。同一次检查再跑一遍不算新的，结果还是那一个。

        按题记，不按表记：只要有一道题考过，就接着往下数。所以考完以后加几道题、换掉几道题再来，不会从头数起。
        """
        with self.lock, self.db:
            if before := self.db.execute("SELECT attempt FROM audits WHERE id = ?", (audit,)).fetchone():
                return before[0]
            used = [self.db.execute("SELECT COUNT(*) FROM used WHERE question = ?", (one,)).fetchone()[0] for one in questions]
            self.db.execute("INSERT INTO audits VALUES (?, ?, ?)", (audit, max(used) + 1, _now()))
            self.db.executemany("INSERT INTO used VALUES (?, ?)", [(one, audit) for one in questions])
            return max(used) + 1

    def history(self, questions):
        """这些题考过的每一次，写成一小段藏在 PR 评论里的文字。下一个 PR 用 remember 读回来，就知道从第几次数起。

        题可能有几千道，只记指纹最小的 32 道：两张表哪怕只有一成的题相同，也几乎一定会碰上。
        """
        some = sorted(questions)[:32]
        with self.lock:
            audits = self.db.execute(f"SELECT DISTINCT id, attempt FROM audits JOIN used ON audit = id WHERE question IN ({','.join('?' * len(some))})"
                                     " ORDER BY attempt, id", some).fetchall()
        return f"<!-- {MARK} {json.dumps({'asked': some, 'audits': audits})} -->"

    def remember(self, text):
        """从以前的 PR 评论里，读回这些题考过几次。"""
        for found in re.findall(rf"<!-- {MARK} (.+?) -->", text):
            one = json.loads(found)
            with self.lock, self.db:
                self.db.executemany("INSERT OR IGNORE INTO audits VALUES (?, ?, ?)", [(audit, attempt, _now()) for audit, attempt in one["audits"]])
                self.db.executemany("INSERT OR IGNORE INTO used VALUES (?, ?)", [(question, audit) for question in one["asked"] for audit, _ in one["audits"]])

    # ---------- 问过的回答 ----------

    def recall(self, name, ask):
        """返回 (回答, 是不是这次新问的)。"""
        found, new = self.recall_many({name: None}, lambda _: [{name: ask()}])
        return found[name], name in new

    def recall_many(self, wanted, ask):
        """wanted 是 {编号: 提问}，返回 ({编号: 回答}, 这次新问的编号)。

        存着的直接用；几处同时要同一个回答时，只有一处真的去问，别处等它；剩下的交给 ask，它问好一批就交回一批 {编号: 回答}。
        """
        found, mine, waiting = {}, {}, {}
        with self.lock:
            for name, question in wanted.items():
                if row := self.db.execute("SELECT reply FROM answers WHERE id = ?", (name,)).fetchone():
                    found[name] = json.loads(row[0])
                elif name in self.asking:
                    waiting[name] = self.asking[name]
                else:
                    mine[name], self.asking[name] = question, Future()
        try:
            for part in ask(mine) if mine else ():
                with self.lock, self.db:  # 两个终端同时在跑时，另一边可能先存了，就用它的
                    self.db.executemany("INSERT OR IGNORE INTO answers VALUES (?, ?)",
                                        [(name, json.dumps(reply, ensure_ascii=False)) for name, reply in part.items()])
                for name, reply in part.items():
                    self.asking[name].set_result(reply)
                found |= part
        except BaseException as error:
            for name in mine:
                if not self.asking[name].done():
                    self.asking[name].set_exception(error)  # 失败的不留，下次重新问
            raise
        finally:
            with self.lock:
                for name in mine:
                    del self.asking[name]
        again = {}
        for name, future in waiting.items():
            try:
                found[name] = future.result()
            except Refused:  # 那边可能是被别的文字连累的，不能算到这边头上，自己再问一次
                again[name] = wanted[name]
        more, new = self.recall_many(again, ask) if again else ({}, set())
        return found | more, new | mine.keys()


class Purse:
    """一次重考的钱包。问之前先按最贵的情况占住，问完再按实际的结，所以同时在问的再多，也不会花过头。"""

    def __init__(self, store, audit="", most=math.inf):
        self.store, self.audit, self.most, self.held, self.room = store, audit, most, [], threading.Condition()

    @property
    def spent(self):
        return self.store._one("SELECT TOTAL(money) FROM spent WHERE audit = ?", self.audit)[0]

    def pay(self, amount):
        if amount:
            self.store._write("INSERT INTO spent VALUES (?, ?, ?)", self.audit, amount, _now())

    @contextmanager
    def hold(self, guess):
        """占住 guess 这么多，出来时放开。剩下的不够占，就等前面在问的先结账；没有人在问了还不够，就停下来。"""
        if self.most == math.inf:
            yield
            return
        with self.room:
            while (spent := self.spent) + sum(self.held) + guess > self.most:
                if not self.held:  # 一笔一笔地记。只记总数的话，小数加加减减会剩下零头，看着像还有人在问，就会一直等下去
                    raise OSError(f"已经花了 {money(spent)}，下一次最多可能要 {money(guess)}，会超过上限 {money(self.most)}。"
                                  "想继续，就加上 --budget 写一个更高的上限，再跑一次同样的命令，跑过的不会重来")
                self.room.wait()
            self.held.append(guess)
        try:
            yield
        finally:
            with self.room:
                self.held.remove(guess)
                self.room.notify_all()


def _now():
    return datetime.now(UTC).isoformat(timespec="seconds")
