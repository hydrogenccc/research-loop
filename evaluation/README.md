# 判得准吗：全部记录

到现在检查过 186 个 AI 写的提交，能证明真有用的 71 个。这里是每一次检查的做法和结果，没赢的也在。

| 测什么 | 怎么测 | 结果 |
|---|---|---|
| [判得对不对](AGENT_LOOPS.md) | DeepSeek 改三种程序，14 串提交，判完再用另一批没用过的题核对 | 56 个提交里 27 个判成真有用，没有一个判错；漏掉 5 个真改进 |
| [换一种程序还准不准](AGENT_RAG.md) | 换成三个文件的 RAG 检索程序，又跑 4 串 | 13 个提交里 7 个判成真有用，没有一个判错 |
| [停在哪一版，换新记录还灵吗](STOP.md) | 先[登记](STOP_PLAN.md)标准，再让 DeepSeek 改 10 串新程序：中文语音助手、英文帮助文章 | 4 条标准都做到。推荐的版本，最多比后面最好的一版低 1.2 个百分点，代码少两成。37 个提交里 22 个真有用、2 个变差了，没有判反 |
| [别人的提交查得了吗](OUTSIDE.md) | Claude Code、Codex、Cursor、Antigravity 改同一个程序，论文公开的 12 串历史 | 80 个提交里 15 个真有用，1 个变差了，64 个看不出 |
| [会不会误报，多少道题才够](SIMULATE.md) | 模拟。真相是自己编的，判没判错数得清 | 一份报告说错的机会约 2%，保证的是不超过 5% |
| [规则为什么这样定](CHOICES.md) | 把几种规则放到上面 17 串真实记录上比 | 现在的规则不掉分，也认出更多真改进 |

前两项和“别人的提交”用的是 [v0.1.0](https://github.com/hydrogenccc/research-loop/tree/v0.1.0)，做法和判断标准都在开跑前[登记](AGENT_LOOPS_PLAN.md)。当时的程序、每组的数据怎么来、逐题的得分，都在那个标签里。后来规则改过，所以拿同一串提交再跑一次，个别“看不出”的会变成有结论。

不联网、不花钱就能重算的，合起来不到一分钟：

```bash
uv run --locked python evaluation/choices.py
uv run --locked python evaluation/simulate.py
uv run --locked python evaluation/loops.py table   # 用存下的记录重写 STOP.md
```

`agent_runs/` 是旧的 17 串，`loop_runs/` 是新的 10 串：每一版的代码，和它在核对题上的逐题得分。
