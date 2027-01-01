# Research Loop

**AI 改了你的智能体，每一处都说“分数涨了”。换一批它没见过的题重考，看看是不是真的。**

![检查报告：整体真的变好了，4 处改动里 2 处真有用，停在第 3 个提交就够了](docs/report.png)

[打开这份报告](https://hydrogenccc.github.io/research-loop/reports/rag.html)，每个提交都能点开看改了什么 · [介绍页](https://hydrogenccc.github.io/research-loop/)，不写代码也能看懂

## 它解决什么问题

你有一个客服机器人，要从 3003 篇帮助文章里，替客户找到能回答他的那一篇。怎么知道它好不好？像考试一样，拿一批有标准答案的题考它，答对几成就是正确率。

你让 AI 去改进它。AI 试了 12 个办法，留下 4 处改动，每一处都说自己让正确率变高了。可是它一直拿同样的 100 道题考自己。反复考，碰巧多对一两道，也会被当成进步。

Research Loop 另外拿 2903 道 AI 没见过的题，把改之前、改之后的每一版都重考一遍，回答三个问题：

| | 上面这个真实的例子 |
|---|---|
| **整体真的变好了吗？** | 真的。正确率从 78.8% 到 86.2% |
| **哪几处真有用？** | 4 处里 2 处真有用，1 处看不出，还有 1 处其实让成绩变差了 |
| **停在第几处就够了？** | 第 3 处。最后一处不要更好，还少写几行代码 |

它只看 Git 里的提交，所以改代码的是 Claude Code、Codex、Cursor 还是人，都一样查。你的仓库不会被改动，用哪一版由你决定。

## 自己跑一遍

不用密钥，约十秒。需要 Python 3.11 以上和 [uv](https://docs.astral.sh/uv/)，支持 macOS 和 [Linux](docs/GUIDE.md#隔离)：

```bash
git clone https://github.com/hydrogenccc/research-loop.git && cd research-loop
uv sync --locked
uv run --locked research-loop audit examples/audit_demo/plan.json origin/main..origin/audit-demo
```

这是另一个真实的例子：DeepSeek 改一个检索程序，留下 5 处改动。

```
整体真的变好了吗：真的变好了。正确率从 33.2% 到 56.6%，+23.4（+20.0 至 +26.8）
哪几处真有用：5 个提交里 2 个真有用。1 个变差了，2 个看不出
停在哪一版就够了：第 2 个提交。能证明后面 3 个提交最多再好 1.0 个百分点，实际答下来没有更高。停在这里少 51 行代码
```

括号里是可信范围：真正的提升多半在这中间。另外会写一份像上面截图那样的网页，可以逐个提交点开看改了什么。

## 判得准吗

到现在一共检查过 186 个 AI 写的提交，**能证明真有用的只有 71 个**：

| 谁写的 | 提交 | 真有用 | 变差了 | 看不出 |
|---|---|---|---|---|
| DeepSeek 改六种程序，比如找相似提问、判断客户意图、把问题变成数据库查询、从帮助文章里找答案 | 106 | 56 | 2 | 48 |
| Claude Code、Codex、Cursor、Antigravity 改同一个程序，[一篇论文](https://arxiv.org/abs/2607.18064)公开的历史 | 80 | 15 | 1 | 64 |

- **判成“真有用”的靠得住。** DeepSeek 那 56 个，再用另一批谁都没用过的题核对：54 个得到证实，另外 2 个也涨了，只是题不够多。没有一个判反。
- **“停在哪一版”也靠得住。** 先公开登记标准，再让 DeepSeek 另外改 10 串程序来验证：推荐的版本，最多比后面最好的一版低 1.2 个百分点；和最后一版比，平均还高 0.5，代码少两成。[看结果](evaluation/STOP.md)
- **AI 自己测的分数靠不住。** 有一串改了 4 处，它自己测从 58 分涨到 64 分；换 2000 道新题重考，从 53.8 到 52.2，没有一处能证明有用。[看这份报告](https://hydrogenccc.github.io/research-loop/reports/voice.html)
- **“看不出”不等于没用**，多半是题不够多。那 48 个里有 6 个其实有用，涨了 0.5 到 6.5 个百分点。
- 做法和判断标准都在开跑前提交到 Git，结果全部公布，包括没赢的。[看全部记录](evaluation/README.md)

## 用在你自己的智能体上

装进你自己的 Python 环境：`uv pip install git+https://github.com/hydrogenccc/research-loop`，再准备三样东西。

**1. 一张带标准答案的题目表** `questions.csv`，至少 100 道，AI 没见过的。想认出 9 个百分点的提升大约要 400 道，想认出 4 个百分点要 2000 道。

```csv
question,answer
我的卡都五天了还没寄到,投诉
新卡要怎么激活？,咨询
```

**2. 一个答题的函数。** 参数名就是表里的列名。要问大模型就加一个 `ask`；已经在用 OpenAI 的 SDK 或 LangChain，就照原来的写法，不用改。

```python
def answer(question, ask):
    return ask(f"客户说：{question}\n这是投诉还是咨询？只回答“投诉”或“咨询”")
```

**3. 一份** `plan.json`，写明哪些文件允许 AI 改：

```json
{
  "goal": "更准地分清投诉和咨询",
  "questions": "questions.csv",
  "editable": ["agent.py"],
  "model": {"name": "deepseek-flash"}
}
```

要问大模型的，把密钥写进当前文件夹的 `.env`：`DEEPSEEK_API_KEY=你的密钥`。换成别家的模型、设花费上限，见[使用手册](docs/GUIDE.md#智能体要问大模型)。

然后把改之前的那个提交，和改完以后的分支告诉它：

```bash
research-loop audit plan.json main..agent
```

断了就把同一条命令再跑一遍，跑过的不会重来。

照着现成的例子改最快：[会问大模型的](examples/agent_demo/README.md)、[有几个文件、要用向量模型的](examples/rag_demo/README.md)、[旧代码里没有现成函数的](examples/audit_demo/README.md)。要用联网搜索、答案不必一字不差，见[使用手册](docs/GUIDE.md)。

## 让每个 PR 自动检查

AI 直接提 PR 时，在仓库里加一个 `.github/workflows/audit.yml`，结果会评论在 PR 下面，[看一个真实的例子](https://github.com/hydrogenccc/research-loop/pull/1)：

```yaml
on: pull_request
permissions:
  contents: read
  pull-requests: write   # 用来评论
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
          require: better   # 没证明变好就不让过。不想拦就去掉
        env:
          DEEPSEEK_API_KEY: ${{ secrets.DEEPSEEK_API_KEY }}   # 计划里用到几个密钥就写几个
```

## AI 想作弊怎么办

被检查的代码是 AI 写的，所以一律不信任它：

| 它可能会 | 怎么挡住 |
|---|---|
| 读标准答案，或者联网去查 | 关在隔离环境里跑：看不到答案和你的文件，不能联网 |
| 改打分程序 | 用改动之前的那一份。你的文件夹里正好是改过的，就停下来告诉你 |
| 换一个更强的模型 | 问模型要经过一个小窗口，模型是定好的，密钥也不在它手里 |
| 多交几次，碰运气 | 同一批题考过几次都记着，一次比一次严，靠次数碰不过去 |

全部的办法和理由见[设计说明](docs/DESIGN.md)。

## 和评测工具有什么不同

只想比两个版本的差别显不显著，用 [NeMo Evaluator](https://docs.nvidia.com/nemo/evaluator/tutorials/compare) 或[微软 Foundry](https://learn.microsoft.com/azure/foundry/how-to/evaluate-results) 就够了。这里管的是 AI 一口气留下的一串提交：

- **沿着提交逐个查**，还告诉你停在哪一个就够。提交再多，误报的机会也不会变大。
- **不信任被检查的代码**，上面那张表就是为它准备的。
- **边考边看也不会误报。** 普通的做法一边加题一边看结果，看到显著就停，误报的机会就从 5% 涨到 26%；这里是 3%。[模拟](evaluation/SIMULATE.md)

## 没有解决的

- **题不够多，小改进就认不出来**，只会标成“看不出”。
- **题是你出的。** 题目有没有漏给 AI，它查不出来。
- **只支持 Python 写的程序**，而且每道题要能单独答。跨题共用记忆的智能体、网页浏览器、单独运行的向量数据库都还不行。
- **只在小任务上验证过**，试过的程序最多三个文件。
- **不帮你改代码。** 它只管检查，改代码交给你正在用的编码智能体。

旧版能自己找改进、自动拼出精简的代码，还能检查训练代码和结果表，为什么去掉见[设计说明](docs/DESIGN.md#去掉了什么)。要用的话在 [v0.1.0](https://github.com/hydrogenccc/research-loop/tree/v0.1.0)。

## 许可证

代码用 [MIT 许可证](LICENSE)。`examples/audit_demo` 和 `examples/agent_demo` 的数据来自 [Banking77](https://github.com/PolyAI-LDN/task-specific-datasets)，作者 PolyAI，许可证是 CC BY 4.0。`examples/rag_demo` 里的文章和题目来自 [WixQA](https://huggingface.co/datasets/Wix/WixQA)，作者 Wix，MIT 许可证。
