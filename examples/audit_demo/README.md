# 示例：复验一串 AI 写的提交

DeepSeek 改一个检索程序，要从 1000 条答过的客户提问里，找出和新提问说的是同一件事的那一条。每个想法在 100 道开发题上跑一次，涨了就提交，一共留下 5 个。它们原样放在 `audit-demo` 分支。

在仓库文件夹里运行，不用密钥，几秒钟：

```bash
uv run --locked research-loop audit examples/audit_demo/plan.json origin/main..origin/audit-demo
```

- `agent.py`：AI 改的文件。主分支上是最初的版本。
- `loop.py`：逐条查找。`task.py`：出题和打分。两个都锁定，提交里改了也不算数。
- `plan.json`：允许改什么，怎么出题、运行、打分。

这串提交来自[真实对照](../../evaluation/AGENT_LOOPS.md)的检索第 1 组。选第 1 组是开跑前就定好的，不是挑出来的。复验用的 1700 道题，DeepSeek 改代码时都没见过。

数据是 `../explore_demo/questions.csv`，来自 [Banking77](https://github.com/PolyAI-LDN/task-specific-datasets) 的测试部分，作者 PolyAI，许可证 CC BY 4.0。
