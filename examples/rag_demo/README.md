# 示例：视频里的客服机器人

客户用英文提问，它从 3003 篇帮助文章里找出能回答的那一篇，也就是 RAG 里“先找资料”的那一步。DeepSeek 改了它 4 处，每一处都说自己有用，提交在 `rag-demo` 分支上。这里把 4 处逐个重考。

不用密钥，不花钱，只要在本机开一个 64 MB 的向量模型。先装 [llama.cpp](https://github.com/ggml-org/llama.cpp)，macOS 上是 `brew install llama.cpp`，然后开着它：

```bash
llama-server -hf CompendiumLabs/bge-small-en-v1.5-gguf:F16 --embedding --pooling cls --port 8080
```

在国内下载慢时，前面加上 `HF_ENDPOINT=https://hf-mirror.com`。另开一个终端，在仓库文件夹里运行：

```bash
uv run --locked --with numpy research-loop audit examples/rag_demo/plan.json origin/main..origin/rag-demo
```

M1 Pro 的 Mac 上约 4 分钟，这几分钟里电脑会发热。算过的向量会记下来，再跑就不用重算。

## 跑出来是什么样

| 改动 | 换新题重考（可信范围） | 判断 |
|---|---|---|
| 1. 每段文字前面加上文章标题 | +8.4（+1.4 至 +15.4） | **真有用** |
| 2. 把问题缩成关键词，再搜一遍 | −0.4（−3.0 至 +2.2） | 看不出 |
| 3. 按段落切分文章，不再每 500 个字符硬切 | +2.7（+0.1 至 +5.4） | **真有用** |
| 4. 拿问题和文章标题单独比一次 | −0.1（−4.0 至 +3.7） | 看不出 |

单位是百分点。只留第 1、3 处，再换 700 道新题：比原来高 6.4（+3.1 至 +10.0），比 4 处全留下高 1.7（−0.7 至 +4.3，还分不清）。视频里的数字来自[另一次实验](../../evaluation/AGENT_RAG.md)，题的分法不同，4 处的判断一样。

## 换成你自己的

- `articles.jsonl` 是知识库，`questions.csv` 是题目和标准答案，`rag/` 是允许 AI 改的代码。
- `plan.json` 里的 `embedding` 改成你用的向量服务，要密钥的写上 `key`，收费的写上 `price`。
- `embed.py` 只是问向量的小工具。你的代码已经在用 `openai` 库或 LangChain，就不需要它，也不用改代码。
- 想让 AI 自己找改进，把 `audit` 换成 `explore`，不写提交范围，另外要有 DeepSeek 的密钥。

文章和题目来自 [WixQA](https://huggingface.co/datasets/Wix/WixQA)，作者 Wix，MIT 许可证，取其中不超过 4000 个字符的文章。题是大模型照着文章写的，已经去掉 DeepSeek 改代码时见过的 100 道。
