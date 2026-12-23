"""让真实模型写 30 份结论，看第一稿有多少会夸大或写错数字。收费，需要 RESEARCH_MODEL_ENV。

uv run --locked python evaluation/writing_eval.py
"""

import json
import random
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from research_loop.study import deepseek_write, facts, judge_runs, text_problems

HERE = Path(__file__).parent
TOPICS = (("标签平滑能提高分类准确率吗？", "accuracy", False), ("预热学习率能降低验证损失吗？", "val_loss", True),
          ("检索重排能提高问答 F1 吗？", "f1", False))


def case(i):
    """差距从明显到没有再到相反，每三份里有一份带失败运行。返回 (计划, 结果)。"""
    rng = random.Random(i)
    question, metric, lower = TOPICS[i % 3]
    n, gap = (5, 10, 20, 30)[i % 4], (.03, .008, 0, .015, -.03)[i % 5] * (-1 if lower else 1)
    plan = {"question": question, "claim": "ours > baseline", "metric": metric, "lower_is_better": lower,
            "methods": ["ours", "baseline"]}
    rows = [{"method": m, "seed": s, "status": "ok",
             metric: round(.7 + (gap if m == "ours" else 0) + rng.gauss(0, .012), 4)}
            for s in range(n) for m in plan["methods"]]
    if i % 3 == 1:
        rows[0] |= {"status": "failed", metric: None}
    return plan, judge_runs(plan, rows, 4)


def one(i):
    plan, report = case(i)
    known, problems, drafts, calls = facts(plan, report, 1 + i % 4), [], [], []
    while len(drafts) < 3:
        answer = deepseek_write(plan, known, problems, calls.append)
        problems = text_problems(answer, known)
        drafts.append({"text": answer["text"], "verdict": answer["verdict"], "problems": problems})
        if not problems:
            break
    return {"case": i, "known": known, "drafts": drafts,
            "tokens": sum(c["input_tokens"] + c["output_tokens"] for c in calls)}


if __name__ == "__main__":
    with ThreadPoolExecutor(5) as pool:
        rows = list(pool.map(one, range(30)))
    (HERE / "writing_runs.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print("检查结果分布", dict(Counter(r["known"]["结论"] for r in rows)))
    print("第一稿有问题", sum(bool(r["drafts"][0]["problems"]) for r in rows), "/", len(rows))
    print("三稿后仍有问题，改用固定句式", sum(bool(r["drafts"][-1]["problems"]) for r in rows))
    print("token", sum(r["tokens"] for r in rows))
