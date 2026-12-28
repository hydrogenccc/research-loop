# 示例：改进一个会问大模型的客服智能体

`agent.py` 问大模型，判断客户的一句话属于 77 种意图里的哪一种。起点是最简单的写法，让 DeepSeek 提 4 个想法来改进它，再逐个复验。

在仓库文件夹里运行，约一分钟，花不到 1 元：

```bash
cp .env.example .env                       # 填上模型名（比如 deepseek-flash）和密钥
export RESEARCH_MODEL_ENV="$PWD/.env"
uv run --locked research-loop explore examples/agent_demo/plan.json
```

- `questions.csv`：题目表，能用的有 596 道。100 道用来找改进，其余封存，只用来复验。
- `examples.csv`：另外 385 条带答案的提问，智能体可以拿去当参考。
- `plan.json`：允许改什么、问哪个模型、最多花多少钱。

## 跑出来是什么样

2026-12-28 跑的一次。想法是模型现想的，每次都不一样。

| 留下的改动 | 开发题 | 没见过的题（区间） | 每题费用 |
|---|---|---|---|
| 挑 6 条最像的示例放进提示词 | +8 | 真有用：+11.6（+0.9 至 +20.0） | 和原来差不多 |
| 示例从 6 条加到 12 条 | +1 | 看不出：0.0（−6.6 至 +6.6） | 变成 1.4 倍 |

单位是百分点。另外两个想法没有涨，没留下。精简版只留第 1 个改动，换 124 道新题再验，比原来高 7.3 个百分点（+0.3 至 +16.0）。智能体答题按高峰价算花了 0.79 元。

数据来自 [Banking77](https://github.com/PolyAI-LDN/task-specific-datasets)，作者 PolyAI，许可证 CC BY 4.0。
