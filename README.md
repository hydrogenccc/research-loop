# Research Loop

**让 AI 连夜改你的代码，早上只收下真正有用的改动。**

[![把 4 处改动换新题重考：2 处真有用，2 处看不出用处](docs/story.jpg)](https://hydrogenccc.github.io/research-loop/demo.mp4)

[▶ 84 秒视频](https://hydrogenccc.github.io/research-loop/demo.mp4)，或者打开[介绍页](https://hydrogenccc.github.io/research-loop/)，逐条点开全部真实记录。

## 它解决什么问题

你有一个客服机器人，从 3003 篇帮助文章里替客户找答案。怎么知道它好不好？像考试一样，拿一批有标准答案的问题考它：100 道题大约能找对 80 道，正确率就是 80%。

你让 AI 连夜改进它。AI 试了 12 个办法，留下 4 处改动，每一处都说自己让正确率变高了。可是 AI 一直用同样的 100 道题考自己。反复考，碰巧多对一两道，也会被当成进步。

Research Loop 换一批 AI 没见过的新题，把每一处改动单独重考。上面这个真实的例子里，4 处只有 2 处是真的。去掉另外 2 处，正确率反而更高，代码还少写了 40 行：

| 版本 | 正确率 |
|---|---|
| 原来 | 79.8% |
| AI 的 4 处改动全留下 | 85.8% |
| 只留真有用的 2 处 | **88.3%** |

正确率另用 1200 道谁都没用过的题算出。最后你会收到两样东西：一份说明，写着每处改动有没有用、差多少；一份只留真有用改动的代码。你原来的代码不会被动到，用不用由你决定。

## 自己跑一遍

不用密钥，几秒钟。需要 Python 3.11 以上和 [uv](https://docs.astral.sh/uv/)，支持 macOS 和 [Linux](#隔离)：

```bash
git clone https://github.com/hydrogenccc/research-loop.git && cd research-loop
uv sync --locked
uv run --locked research-loop audit examples/audit_demo/plan.json origin/main..origin/audit-demo
uv run --locked research-loop-desk     # 在页面里看每处改动的结果和代码
```

这是另一个真实例子：AI 改一个检索程序，留下 5 处改动，自己测的正确率从 29% 涨到 60%。重考以后，只有前 2 处真有用。去掉后 3 处，正确率几乎一样，多写的代码少了一半。想跑最上面那个客服机器人，见 [`rag_demo`](examples/rag_demo)：同样不用密钥，在本机开一个向量模型，约 4 分钟。

![5 处改动的重考结果](docs/audit.png)

命令和文档里有三个词要先认识：**提交**，就是 Git 里的一次代码改动；**复验**，就是换新题重考；**精简版**，就是只留真有用改动的那份代码。

## 判得准吗

让 DeepSeek 改四种程序，它自己测着涨了就留下：找出意思相同的旧提问；判断客户一句话想办什么事，也就是意图识别；把问题变成数据库查询；还有上面的客服机器人。复验判完以后，再用一批谁都没用过的题核对：

| 改的程序 | 判成 | 几处 | AI 自己测，平均涨 | 新题核对，平均涨 |
|---|---|---|---|---|
| 找相似提问、判断客户意图、查数据库，13 组 | **真有用** | 27 | 12.7 | 12.0 |
| | 看不出 | 29 | 2.3 | 0.7 |
| 上面的客服机器人，4 组 | **真有用** | 7 | 4.1 | 5.7 |
| | 看不出 | 6 | 2.0 | −0.5 |

单位是百分点。**判成“真有用”的 34 处，没有一处判错**：32 处在新题上得到证实，另外 2 处也涨了，只是题不够多。漏掉的真改进有 5 处，都不到 7 个百分点。

只留真有用的改动，AI 多写的代码平均少一半；正确率有高有低，平均低 1.3 个百分点。另有一组的精简版当时拆坏了，没有算进去，原因已经修好。做法和判断标准都在开跑前提交到 Git，[前 14 组](evaluation/AGENT_LOOPS.md)和[后 4 组](evaluation/AGENT_RAG.md)全部公布，其中一组跑到一半花光了预算，没有结果。

也复验过别人的提交。论文 [Autoresearch with Coding Agents](https://arxiv.org/abs/2607.18064) 公开了 Claude Code、Codex、Cursor、Antigravity 改同一个程序的 Git 历史，一共 80 个提交：15 个真有用，全在每串的前三步；1 个让成绩变差了；其余 64 个用 107 道题分不出来。[逐个看](evaluation/OUTSIDE.md)

## 怎么用

先装进你自己的 Python 环境：`uv pip install git+https://github.com/hydrogenccc/research-loop`。

再准备三样东西。一张带标准答案的题目表 `questions.csv`，至少 100 道题，也可以是 JSONL：

```csv
question,answer
How do I locate my card?,card_arrival
```

一个答题的函数，写在 `agent.py` 里。参数名就是表里的列名，要问大模型就再加一个 `ask`，要算向量就加 `embed`：

```python
def answer(question, ask):
    return ask(f"Which intent is this? {question}")
```

一份 `plan.json`，写明允许 AI 改哪些文件或文件夹：

```json
{
  "goal": "提高客服意图识别的正确率",
  "questions": "questions.csv",
  "editable": ["agent.py"],
  "model": {"name": "deepseek-flash"}
}
```

然后看你手上有什么：

```bash
research-loop audit plan.json main..agent    # 已经有一串 AI 写的提交：逐个复验
research-loop explore plan.json              # 还没有：让 AI 自己找改进，再复验
research-loop diff --proven <编号>           # 取出只含真有用改动的补丁，跑完会打印现成的命令
```

- **题怎么分**：一小部分留给 AI 找改进，其余封存，只用来复验。开始前会告诉你，这些题大约能认出多大的提升。
- **别让 AI 先看到这张表**：复验已有的提交时，表最好放在仓库外面，`questions` 写它的路径就行。
- **答案不必一模一样时**：写一个 `check.py`，里面的 `check(row, got)` 返回 0 到 1 的得分，计划里加上 `"check": "check.py"`。
- **智能体有好几个文件时**：`editable` 只写允许 AI 改的，代码引用到的其他 `.py` 会自动带上。知识库这类文件要写进 `readable`，见[计划里还能写什么](#计划里还能写什么)。
- **一张表装不下时**：比如要改的是训练代码，就[自己写出题和打分](#自己写出题和打分)。

四个示例可以照着改：

- [`audit_demo`](examples/audit_demo)：复验检索程序的提交，不用密钥。
- [`rag_demo`](examples/rag_demo)：视频里的客服机器人，三个文件的 RAG 检索程序，用本机的向量模型。
- [`agent_demo`](examples/agent_demo)：用一张题目表，改进会问大模型的客服意图识别智能体。
- [`explore_demo`](examples/explore_demo)：改进一段训练代码，也可以换成开源编码智能体 Aider 来改。

### 让每个 PR 自动复验

AI 直接提 PR 时，在仓库里加一个 `.github/workflows/audit.yml`，结果会评论在 PR 下面，精简版的补丁也在里面，[看一个真实的例子](https://github.com/hydrogenccc/research-loop/pull/1)：

```yaml
on: pull_request
permissions:
  contents: read
  pull-requests: write   # 用来评论。不想评论就去掉这行和下面的 comment，结果在运行摘要里
jobs:
  audit:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with:
          ref: ${{ github.base_ref }}   # 出题和打分用主分支上的，PR 里改了也不算数
          fetch-depth: 0
      - uses: hydrogenccc/research-loop@main
        with:
          plan: plan.json
          range: HEAD..${{ github.event.pull_request.head.sha }}
          comment: true
          requirements: requirements.txt   # 智能体用到的第三方库，没有就不写
        env:
          DEEPSEEK_API_KEY: ${{ secrets.DEEPSEEK_API_KEY }}   # 计划里用到几个密钥就写几个，不问模型就不写
```

只有 `.github/` 里的文件例外：GitHub 会用 PR 里的那一份，所以改到它的 PR 要人先看。别人从 fork 提的 PR 也能复验，只是拿不到密钥，也不能评论：要问模型的智能体跑不了，结果只写在运行摘要里。这也是 GitHub 定的。

### 复验提交时发生了什么

1. 从 Git 里取出每个提交的代码，在隔离环境里答同样的、没见过的题。你的仓库不会被改动，记录另存在 `.research-loop/`，不会进 Git。
2. 相邻两版逐题比较。每答一批题看一次，差别大的早早停下，看不到希望的也停；其余的答完再检验一次。逐个提交和整体的结论，同时成立的把握是 95%。
3. 去掉没证实的提交，做成精简版。先试它坏没坏，再换一批新题，和原来的、全部留下的各比一次。这两个结论另算，把握也是 95%。
4. 报告写明每个提交的差距、区间和费用变化，由你决定用哪一版。

- **提交缠在一起**：几个提交常常改到同一处，程序没法单独去掉其中一个。加 `--untangle` 可以让模型来拆，会把代码发给它；拆出来的照样换新题检验。
- **出多少题**：复验用 240 道题，大约能认出 10 个百分点的提升；480 道能认出 7 个，960 道能认出 5 个（[模拟](evaluation/ITEM_SIM.md)，八成把握）。
- **题数要事先定好**：最灵敏的一次检验留到题全部答完才做。看了结果再加题，误报会变多，所以想查得更细，就换一批没用过的新题。
- **打分最好非对即错**：得分带小数也能用，只是会保守一些，同样的提升要多答约三成的题。

### 要改的是会问模型的智能体

在计划里写明模型，代码就能通过一个小窗口问它。`ask(提示词)` 返回回答的文字，`embed(一组文字)` 返回一组向量，`rerank(问题, 一组文字)` 给每段文字打相关分；也可以用 OpenAI 的 SDK 或者 LangChain，流式、异步、函数调用都行。

```json
"model": {
  "name": "deepseek-flash", "prices": {"input": 2, "cached": 0.04, "output": 8}, "budget": 5,
  "embedding": {"name": "text-embedding-v4", "url": "https://dashscope.aliyuncs.com/compatible-mode/v1", "key": "DASHSCOPE_API_KEY", "price": 0.5}
}
```

`embedding` 是 RAG 用的向量模型，可以和对话模型不是一家。重排模型写在 `rerank` 里，字段和它一样。用到哪种就写哪种，单价都是每百万 token 的。

- **密钥不给它**：放在环境变量里，或者 `RESEARCH_MODEL_ENV` 指向的 `.env` 里，由外面的程序代问。模型换不了，提问次数也有上限（`calls`，用题目表时默认平均每道题 10 次）。
- **写死的地址不用改**：代码里写着 `OpenAI(base_url="https://…")` 也会改走这个窗口，所以以前的提交原样就能复验。只管用 `openai` 库的代码，LangChain 也算。
- **换别的模型**：接口是 OpenAI 格式的就行。`url` 写地址，到 `/chat/completions` 或 `/embeddings` 前面为止；`key` 写密钥的变量名，不写就不带密钥，本机的 Ollama、llama-server 这样用。实际试过的是 DeepSeek 和 llama-server。
- **重排接口**：`url` 写到 `/rerank` 前面为止；结尾是 `/reranks` 的要写全，比如[阿里云百炼](https://help.aliyun.com/zh/model-studio/rerank)。自己发请求的代码，把地址换成环境变量 `OPENAI_BASE_URL` 加 `/rerank`；各家自己的 SDK 不会自动改道。实际试过的是 llama-server。
- **知识库不用先建索引**：同一段文字在一次复验里只算一次向量，各版代码共用，每次运行都重新载入也不慢。
- **花费有上限**：对话和向量合在一起，花到 `budget` 就停，跑完的都留着，`resume --budget` 可以接着跑。提想法的钱另算，12 个想法约 0.1 元。
- **太费钱的改法退回去**：AI 会用烧钱的办法涨分，比如把几百条示例全塞进提示词。所以找改进时先算好，留下它以后钱还够不够复验，不够就让它换省钱的做法。
- **省钱**：几版代码答同一批题时，一模一样的提问只真的问一次。

### 计划里还能写什么

| 字段 | 什么时候写 |
|---|---|
| `readable` | 代码要读知识库、示例这类文件时，写文件或文件夹。只能看，不能改 |
| `call` | 答题的函数不是 `agent.py` 里的 `answer`，比如 `"app.bot.reply"` |
| `columns` | 代码能看到题目表的哪几列。默认只给函数参数里写明的，参考解析这类列看不到 |
| `check` | 答案不必一模一样时，自己写怎么算对 |
| `timeout` | 答完一批题最多几秒。问模型时按题数估，一道题要问很多轮就写大些 |
| `context` | 想让 AI 知道的背景，找改进时用 |
| `ideas` | 让 AI 试几个想法，默认 12 |

### 自己写出题和打分

不写 `questions`，换成三条命令，可以照着 [`audit_demo`](examples/audit_demo) 改：

| 命令 | 做什么 | 谁写 |
|---|---|---|
| `prepare` | 出题，答案单独存放 | 你，锁定不让改 |
| `run` | 运行要改进的程序，输出答案 | AI 可以改 |
| `score` | 对照答案打分，最后一行输出 JSON | 你，锁定不让改 |

每道题各答各的、互不影响时，写上 `"by_item": true`，`score` 要多输出 `items`，也就是每道题的得分。

### 要改的是训练代码

训练一次会同时影响所有题，所以不写 `by_item`，按随机种子复验：先用 3 个种子快速挑选，再换新种子证实，最后打开封存的测试集，只开一次。

### 让 AI 自己找改进

默认用 DeepSeek 提想法：复制 `.env.example` 为 `.env` 填好，再运行 `export RESEARCH_MODEL_ENV="$PWD/.env"`。也可以在计划里写 `"agent": ["命令", "参数"]`，换成你自己的编码智能体，已用 Aider 0.86.2 跑通。

- **会发出去什么**：允许修改的代码、计划里的说明、每个想法的结果和报错，以及开发题的错例。复验用的题不会发给它。
- **断了接着跑**：`research-loop resume <编号>`，跑过的和问过的都不重复。

### 隔离

AI 写的代码不能联网，读不到你的文件和答案，也用不了电脑上的其他程序。没有隔离环境时会拒绝运行。外部编码智能体自己要联网，所以以你的权限运行，只是看不到题目所在的文件夹和 Git 历史。

macOS 不用装东西。Linux 要先装 bubblewrap，Ubuntu 24.04 以上还要允许普通用户使用它：

```bash
sudo apt-get install -y bubblewrap
sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0
```

## 和评测工具有什么不同

比较两次结果的差别显不显著，不少工具都会，比如 [NeMo Evaluator 的 `nel compare`](https://docs.nvidia.com/nemo/evaluator/tutorials/compare) 和[微软 Foundry](https://learn.microsoft.com/azure/foundry/how-to/evaluate-results)。只想比两个版本，用它们就够了。这里多做了三件事：

- **沿着一串提交逐个查**：所有提交共用一份错误率，提交再多，误报的机会也不会变大。
- **不信任被检查的代码**：关在隔离环境里跑，看不到答案，改了打分程序也没有用。
- **交出能直接用的代码**：去掉没证实的改动，换新题再验一次，不只给一张表。

## 没有解决的

- **不保证分数最高。** 题不够多时，小改进会标成“看不出”，精简版会把它们一起去掉。只想冲分不需要它；改动要长期保留、写进报告时才值得用。
- **题是你出的。** 数据划分有没有泄漏，它查不出来。同一批题反复用来复验会失效，它会写明用过几次，但不会拦。
- **只支持 Python 写的程序。** 它能用对话、向量、重排三种接口，用不了联网搜索和浏览器，也连不上单独运行的向量数据库。
- **只在小任务上验证过。** 试过的程序最多三个文件，没有试过大模型训练和 GPU。让 AI 自己找改进，只试过 DeepSeek 和 Aider。

更多取舍见[决策记录](docs/decisions/0004-agents-and-audit.md)。

## 还有两个小工具

手上是两种方法要比，或者一张现成的结果表时，见[比较两种方法、检查已有的结果](docs/compare.md)。

## 测试与评测

```bash
uv run --locked --extra mcp python -m unittest discover -s tests
uv run --locked python evaluation/item_sim.py       # 模拟：逐个复验能不能认出真改进
uv run --locked python evaluation/explore_sim.py    # 模拟：按种子复验
uv run --locked python evaluation/stopping.py       # 模拟：中途看结果会不会误报
uv run --locked python evaluation/run_eval.py       # 埋入问题的 30 个案例
```

真实对照要下载数据、用 DeepSeek，收费，做法写在 `evaluation/agent_loops.py` 和 `explore_real.py` 开头。复验别人的提交不花钱，见 `evaluation/outside.py`。

## 许可证

代码用 [MIT 许可证](LICENSE)。示例数据 `questions.csv` 来自 [Banking77](https://github.com/PolyAI-LDN/task-specific-datasets)，作者 PolyAI，许可证是 CC BY 4.0。`examples/rag_demo` 里的文章和题目来自 [WixQA](https://huggingface.co/datasets/Wix/WixQA)，作者 Wix，MIT 许可证。
