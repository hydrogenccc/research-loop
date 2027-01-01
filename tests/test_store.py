"""记录、次数和钱包。"""

import sqlite3
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from research_loop.store import Purse, Store


class AttemptTest(unittest.TestCase):
    def test_counts_how_often_questions_were_used(self):
        store, questions = Store(), [f"q{i}" for i in range(50)]
        self.assertEqual([store.attempt(name, questions) for name in ("甲", "乙", "甲", "丙", "乙")], [1, 2, 1, 3, 2])  # 同一次检查再跑，不算新的

    def test_adding_or_changing_a_few_questions_does_not_start_over(self):
        store, questions = Store(), [f"q{i}" for i in range(50)]
        store.attempt("甲", questions)
        self.assertEqual(store.attempt("加了一道", [*questions, "新题"]), 2)
        self.assertEqual(store.attempt("只留下一道", ["q0", *(f"新{i}" for i in range(50))]), 3)
        self.assertEqual(store.attempt("全是新题", [f"全新{i}" for i in range(50)]), 1)


    def test_attempts_are_handed_from_one_pull_request_to_the_next(self):
        """每个 PR 在 GitHub 上都从空的记录开始。考过几次写在评论里，下一个 PR 读回来接着数。"""
        questions, comments = [f"{i:03}" for i in range(500)], "先看看再说\n"
        for number in range(1, 5):
            store = Store()
            store.remember(comments)
            store.remember(comments)  # 同一条评论读两遍，不会多数
            self.assertEqual(store.attempt(f"第 {number} 个 PR", questions), number)
            self.assertEqual(store.attempt("第 1 个 PR", questions), 1)  # 考过的再跑一次，还是原来那次
            comments = f"### 结果\n{store.history(questions)}\n"  # 每条评论都带着全部的历史，以前的删了也不要紧
        store = Store()
        store.remember(comments)
        self.assertEqual(store.attempt("换掉一大半的题", [*questions[::3], *(f"新{i}" for i in range(300))]), 5)
        self.assertEqual(store.attempt("全是新题", [f"全新{i}" for i in range(500)]), 1)


class StoreTest(unittest.TestCase):
    def test_keeps_runs_and_verdicts_between_sessions(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / ".research-loop" / "store.sqlite3"
            store = Store(path)
            store.keep_run("a", {"status": "ok", "题": 1})
            store.keep_run("a", {"status": "后来的不覆盖"})
            store.keep_verdict("b", {"verdict": "真有用"})
            store.close()
            self.assertEqual((path.parent / ".gitignore").read_text("utf-8"), "*\n")
            store = Store(path)
            self.assertEqual((store.run("a"), store.run("没有"), store.verdict("b")), ({"status": "ok", "题": 1}, None, {"verdict": "真有用"}))
            store.close()

    def test_a_file_from_another_version_is_not_misread(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "old.sqlite3"
            db = sqlite3.connect(path)
            db.execute("PRAGMA user_version=99")
            db.close()
            with self.assertRaisesRegex(OSError, "删掉它再跑"):
                Store(path)

    def test_the_same_question_asked_at_once_is_asked_once(self):
        store, asked, gate = Store(), [], threading.Event()

        def ask():
            asked.append(1)
            gate.wait(5)
            return "答"
        found = []
        threads = [threading.Thread(target=lambda: found.append(store.recall("问", ask))) for _ in range(5)]
        [one.start() for one in threads]
        gate.set()
        [one.join() for one in threads]
        self.assertEqual((len(asked), {answer for answer, _ in found}, sum(new for _, new in found)), (1, {"答"}, 1))

    def test_a_failed_question_is_asked_again(self):
        store = Store()

        def fail():
            raise OSError("断网")
        with self.assertRaises(OSError):
            store.recall("问", fail)
        self.assertEqual(store.recall("问", lambda: "答"), ("答", True))


class PurseTest(unittest.TestCase):
    def test_money_is_set_aside_before_asking(self):
        """同时有 20 处要问，每次最多 1 元、实际 0.5 元，上限 5 元：怎么抢都不会超过。"""
        store = Store()
        purse, done = Purse(store, "甲", 5), []

        def ask():
            try:
                with purse.hold(1):
                    purse.pay(.5)
                done.append(True)
            except OSError as error:
                done.append(str(error))
        threads = [threading.Thread(target=ask) for _ in range(20)]
        [one.start() for one in threads]
        [one.join() for one in threads]
        self.assertEqual((purse.spent, done.count(True)), (4.5, 9))  # 花到 4.5 时，再问一次就可能超过
        self.assertIn("已经花了 4.5，下一次最多可能要 1，会超过上限 5", next(one for one in done if one is not True))

    def test_each_audit_has_its_own_purse(self):
        store = Store()
        Purse(store, "甲").pay(3)
        self.assertEqual((Purse(store, "甲").spent, Purse(store, "乙").spent), (3, 0))

    def test_money_held_by_a_failed_question_is_given_back(self):
        purse = Purse(Store(), "甲", 1)
        with self.assertRaises(ValueError), purse.hold(1):
            raise ValueError
        with purse.hold(1):
            pass

    def test_it_never_waits_for_nobody(self):
        """0.1 + 0.2 - 0.2 - 0.1 不等于 0。要是拿剩下的总数来看还有没有人在问，就会一直等下去。"""
        purse = Purse(Store(), "甲", 1)
        with purse.hold(.1), purse.hold(.2):
            pass
        with self.assertRaisesRegex(OSError, "会超过上限 1"), purse.hold(2):
            pass


if __name__ == "__main__":
    unittest.main()
