# 示例：首页上的客服机器人

客户用英文提问，它从 3003 篇帮助文章里找出能回答的那一篇，也就是 RAG 里“先找资料”的那一步。DeepSeek 改了它 4 处，每一处都说自己有用，提交在 `rag-demo` 分支上。

不用密钥，不花钱，只要在本机开一个 64 MB 的向量模型。先装 [llama.cpp](https://github.com/ggml-org/llama.cpp)，macOS 上是 `brew install llama.cpp`，然后开着它：

```bash
llama-server -hf CompendiumLabs/bge-small-en-v1.5-gguf:F16 --embedding --pooling cls --port 8813
```

在国内下载慢时，前面加上 `HF_ENDPOINT=https://hf-mirror.com`。另开一个终端，在仓库文件夹里运行：

```bash
uv run --locked --with numpy research-loop audit examples/rag_demo/plan.json origin/main..origin/rag-demo
```

M1 Pro 的 Mac 上约 4 分钟，大半时间在算向量，这几分钟里电脑会发热。算过的会记下来，再跑就不用重算。

## 跑出来是什么样

整体真的变好了：正确率从 78.8% 到 86.2%。停在第 3 个提交就够了。

| 改动 | 换新题重考（可信范围） | 判断 |
|---|---|---|
| 1. 每段文字前面加上文章标题 | +7.2（+4.3 至 +11.0） | **真有用** |
| 2. 把问题缩成关键词，再搜一遍 | +0.1（−2.1 至 +2.0） | 看不出 |
| 3. 按段落切分文章，不再每 500 个字符硬切 | +2.8（+0.2 至 +5.1） | **真有用** |
| 4. 拿问题和文章标题单独比一次 | −1.6（−3.0 至 −0.3） | 变差了 |

单位是百分点。开头会提醒“`questions.csv` 也在仓库里，AI 可能见过答案”。这一串不用担心：DeepSeek 改代码时，只见过另外 100 道题，已经从表里去掉了。

## 换成你自己的

- `articles.jsonl` 是知识库，`questions.csv` 是题目和标准答案，`rag/` 是允许 AI 改的代码。
- `plan.json` 里的 `embedding` 改成你用的向量服务，要密钥的写上 `key`，收费的写上 `price`。
- `embed.py` 只是问向量的小工具。你的代码已经在用 `openai` 库或 LangChain，就不需要它，也不用改代码。

文章和题目来自 [WixQA](https://huggingface.co/datasets/Wix/WixQA)，作者 Wix，MIT 许可证，取其中不超过 4000 个字符的文章。题是大模型照着文章写的，比真实客户的提问好找。
