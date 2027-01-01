# 示例：会问大模型的客服智能体

客户发来一句话，`agent.py` 问大模型：这句话属于 77 种意图里的哪一种？最初的写法只把 77 个名字列给模型。DeepSeek 改了一处：再挑 8 条最像的、带答案的提问放进去做参考。它在 100 道题上自己试过，说涨了 5 分。提交在 `agent-demo` 分支上。

要一个 [DeepSeek 的密钥](https://platform.deepseek.com)，约一分钟，花五毛多钱。在仓库文件夹里，把 `.env.example` 复制成 `.env`，填上密钥，再运行：

```bash
uv run --locked research-loop audit examples/agent_demo/plan.json origin/main..origin/agent-demo
```

开头会提醒你确认 AI 没见过 `questions.csv`。这里可以放心：DeepSeek 改代码时没见过，放进仓库只是为了让你能照着跑。

## 跑出来是什么样

整体真的变好了：正确率从 71.0% 到 81.6%，+10.6（+7.2 至 +14.5）。每道题的费用是原来的 1.2 倍。

模型每次的回答会有一点不同，所以你跑出来的数字不会一模一样。

在这之前还用另外 500 道题跑过一次，是 +9.6（+6.1 至 +13.8），也是真有用。那批题和另一个示例有重复，里面还有 DeepSeek 见过的，所以换掉了。

## 里面有什么

- `questions.csv`：500 道题，用来重考。
- `examples.csv`：另外 385 条带答案的提问，智能体可以拿去当参考。
- `plan.json`：允许改什么、问哪个模型、单价多少、最多花多少钱。

数据来自 [Banking77](https://github.com/PolyAI-LDN/task-specific-datasets)，作者 PolyAI，许可证 CC BY 4.0。
