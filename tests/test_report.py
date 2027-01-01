"""报告怎么写。数据是编的，不用真的跑。"""

import json
import unittest
from dataclasses import replace

from research_loop.judge import BETTER, BROKEN, UNSURE, WORSE, Found, Stop
from research_loop.report import (
    Report,
    Version,
    answers,
    as_html,
    as_json,
    as_markdown,
    as_text,
    headline,
    points,
    take,
)


def version(number, verdict="", gap=.0, title="改一下", **more):
    found = Found(verdict, gap, gap - .02, gap + .02, 500, 40) if verdict and verdict != BROKEN else Found(verdict, error="坏了" if verdict else "")
    return Version(**{"commit": f"abc{number}234567890", "title": title, "versus": number - 1 if number else None, "found": found, "right": None if verdict == BROKEN else .6,
                      "price": 0, "dearer": None, "lines": 3, "diff": "--- a/x\n+++ b/x\n@@ -1 +1 @@\n-旧\n+新\n", "slips": ""} | more)


def report(*versions, whole=None, stop=None, **more):
    versions = (version(0, title="改动之前"), *versions)
    return Report(**{"goal": "答得更准", "metric": "正确率", "versions": versions, "last": len(versions) - 1, "whole": whole or Found(BETTER, .08, .05, .11, 500, 60),
                     "stop": stop or Stop(1, .01, .004, .09), "margin": .03, "attempt": 1, "questions": 800, "fewer": 12, "dearer": None, "spent": 0, "notes": ()} | more)


class NumberTest(unittest.TestCase):
    def test_points_are_easy_to_read(self):
        self.assertEqual([points(x) for x in (.084, -.004, 0, .5, -.0002, .00001)], ["+8.4", "−0.4", "0.0", "+50.0", "−0.02", "0.0"])


class AnswerTest(unittest.TestCase):
    def said(self, found):
        return ["：".join(one) for one in answers(found)]

    def test_three_questions(self):
        whole, each, end = self.said(report(version(1, BETTER, .09), version(2, UNSURE), version(3, WORSE, -.04)))
        self.assertEqual(whole, "整体真的变好了吗：真的变好了：正确率从 60.0% 到 60.0%，+8.0（+5.0 至 +11.0）")
        self.assertEqual(each, "哪几处真有用：3 个提交里 1 个真有用：1 个变差了，1 个看不出")
        self.assertEqual(end, "停在哪一版就够了：第 1 个提交：能证明后面 2 个提交最多再好 1.0 个百分点，实际答下来高 0.4。停在这里少 12 行代码")

    def test_the_headline_says_what_to_do(self):
        better, same = Found(BETTER, .08, .05, .11, 500, 60), Found(UNSURE, .01, -.01, .03, 500, 60)
        for whole, at, said in ((better, 2, "整体真的变好了"), (better, 1, "整体真的变好了，停在第 1 个提交就够了"), (same, 0, "看不出整体有没有变好，不建议合并"),
                                (same, 1, "看不出整体有没有变好，一定要用的话，停在第 1 个提交就够了"),
                                (same, 2, "看不出整体有没有变好"), (Found(WORSE, -.1, -.2, -.05, 500, 60), 0, "整体变差了，不建议合并")):
            with self.subTest(said):
                found = report(version(1, BETTER), version(2, UNSURE), whole=whole, stop=Stop(at))
                self.assertEqual(headline(found), said)
                self.assertTrue(as_text(found).startswith(f"答得更准：{said}\n"))
                self.assertTrue(as_markdown(found).startswith(f"### {said}\n"))

    def test_one_commit_has_two_questions(self):
        found = report(version(1, BETTER, .09), stop=Stop(1, risk=.11))
        self.assertEqual([one.split("：")[0] for one in self.said(found)], ["整体真的变好了吗", "停在哪一版就够了"])
        self.assertIn("第 1 个提交，也就是最后一版：再往前一版，可能差到 11.0 个百分点", self.said(found)[1])
        self.assertEqual(take(found), "")
        self.assertIn("  1. abc1234 真有用 +9.0（+7.0 至 +11.0）  改一下", as_text(found))

    def test_says_when_nothing_is_worth_merging(self):
        found = report(version(1, UNSURE), version(2, UNSURE), whole=Found(UNSURE, .002, -.01, .012, 800, 9), stop=Stop(0, .012, 0))
        self.assertIn("改动之前的那一版，不建议合并：能证明这些提交最多再好 1.2 个百分点，实际答下来没有更高", self.said(found)[2])

    def test_says_when_there_are_too_few_questions(self):
        found = report(version(1, BETTER, .05), version(2, UNSURE), stop=Stop(2, risk=.061, sure=False))
        self.assertTrue(self.said(found)[2].endswith("再往前一版，可能差到 6.1 个百分点。题再多些，也许能停得更早"))

    def test_an_earlier_version_that_costs_more_is_pointed_out(self):
        self.assertIn("它每题的费用是最后一版的 1.6 倍", self.said(report(version(1, BETTER), version(2, UNSURE), dearer=1.61))[2])
        self.assertNotIn("费用", self.said(report(version(1, BETTER), version(2, UNSURE), dearer=1.05))[2])

    def test_broken_versions(self):
        found = report(version(1, BETTER, .09), version(2, BROKEN), last=1, stop=Stop(1, risk=.1))
        self.assertIn("最后 1 个提交跑不起来，这里比的是第 1 个", self.said(found)[0])
        self.assertIn("2. abc2234 跑不了  改一下\n     坏了", as_text(found))
        found = report(version(1, BROKEN), last=0, whole=Found(BROKEN, error="坏了"), stop=Stop(0))
        self.assertEqual(self.said(found), ["整体真的变好了吗：没法比：没有一个提交跑得起来。坏了", "停在哪一版就够了：改动之前的那一版：后面没有一版跑得起来"])
        found = report(version(1, BROKEN), version(2, BETTER, versus=0), stop=Stop(2, risk=.1))
        self.assertIn("前一个提交跑不起来，所以和改动之前的比", as_text(found))

    def test_questions_that_cannot_tell_are_pointed_out(self):
        for right, said in ((0, "多半是答案的写法和标准答案对不上"), (1, "改动之前就全答对了，题太容易")):
            same = replace(version(1, UNSURE), right=right)
            found = replace(report(same, whole=Found(UNSURE)), versions=(replace(version(0), right=right), same))
            self.assertIn(said, self.said(found)[0])

    def test_says_how_many_questions_would_be_enough(self):
        def said(**found):
            return self.said(report(version(1, UNSURE), whole=Found(**{"verdict": UNSURE, "diff": .01, "low": -.01, "high": .03, "items": 500} | found)))[0]
        self.assertTrue(said().endswith("。照这个差距，大约要 3000 道题才分得清"), said())
        self.assertNotIn("大约要", said(diff=0) + said(diff=.001) + said(verdict=BETTER, low=.001))  # 差得太少，要的题多得没有意义

    def test_wide_ranges_are_explained(self):
        early = "有的提交范围比较宽：已经有了结论，就没有再答下去"
        self.assertIn(early, as_text(report(version(1, BETTER, .09))))
        self.assertNotIn(early, as_text(report(version(1, BETTER, .09), questions=500)) + as_text(report(version(1, UNSURE))))

    def test_using_the_same_questions_again_is_told(self):
        self.assertIn("同时都对的把握是 95%", as_text(report(version(1, BETTER))))
        self.assertIn("已经考过 2 次，所以这次的标准更严。不管再考多少次，所有判断同时都对的把握都不低于 90%", as_text(report(version(1, BETTER), attempt=3)))

    def test_requirements(self):
        for require, passed, said in (("better", True, "证明整体真的变好：达到了"), ("no-worse", False, "证明整体最多差 3 个百分点：没有达到")):
            found = report(version(1, BETTER), require=require, passed=passed)
            for shown in (as_text(found), as_markdown(found), as_html(found)):
                self.assertIn(said, shown)


class FormatTest(unittest.TestCase):
    def test_a_title_cannot_break_the_comment(self):
        text = as_markdown(report(version(1, BETTER, .09, title="有用 | <b>@octocat</b> `x"), version(2, UNSURE)))
        self.assertTrue(text.startswith("### 整体真的变好了"))
        row = next(line for line in text.splitlines() if line.startswith("| 1 |"))
        self.assertIn("有用 \\| &lt;b&gt;@\u200boctocat&lt;/b&gt; \\`x | **真有用**<br>+9.0", row)  # 不多出一列，不变成网页代码，也 @ 不到人
        self.assertEqual(row.replace("\\|", "").count("|"), 4)
        self.assertIn("git switch -c picked abc1234567890", text)

    def test_a_comment_is_never_too_long(self):
        text = as_markdown(report(*(version(i, UNSURE, title="很长的标题" * 50) for i in range(1, 400))))
        self.assertLess(len(text), 65_000)
        self.assertIn("后面的放不下了", text)
        self.assertIn("Research Loop", text)

    def test_the_page_stands_alone(self):
        found = report(version(1, BETTER, .09, title="<script>alert(1)</script>", diff="+" + "<b>\n" * 900), version(2, BROKEN), version(3, WORSE, -.04, versus=1), notes=("留意<这个>",))
        page = as_html(found)
        self.assertNotIn("<script", page)
        self.assertNotIn("<b>\n", page)
        self.assertNotRegex(page, r"(src|href)=(?!'https://github.com/hydrogenccc)")  # 不从别处加载东西
        for part in ("留意&lt;这个&gt;", "停在这里就够了", "后面还有 500 行，用 git show abc1234567890 看全部", "git switch -c picked abc1234567890"):
            self.assertIn(part, page)
        self.assertEqual(page.count("<details>"), 3)

    def test_json_has_everything(self):
        found = json.loads(as_json(report(version(1, BETTER, .09), version(2, UNSURE))))
        self.assertEqual((found["versions"][1]["found"]["verdict"], found["stop"]["at"], found["take"]), (BETTER, 1, "git switch -c picked abc1234567890"))
        self.assertEqual(found["answers"][0]["answer"], "真的变好了")


class HistoryTest(unittest.TestCase):
    def test_how_often_the_questions_were_used_is_hidden_in_the_comment(self):
        many = report(*(version(i, UNSURE, title="很长的标题" * 50) for i in range(1, 400)), history="<!-- research-loop-history {} -->")
        self.assertTrue(as_markdown(many).endswith("<!-- research-loop-history {} -->\n"))
        self.assertLessEqual(len(as_markdown(many)), 60_001)
        self.assertNotIn("research-loop-history", as_text(many) + as_html(many))


if __name__ == "__main__":
    unittest.main()
