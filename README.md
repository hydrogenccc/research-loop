# Research Loop

**AI 改了一晚上代码，哪些提交真的有用？逐个复验，只把经得起复验的部分交给你。**

“改一次、跑一次、涨了就留”会把运气当成改进。下面是真实的例子：DeepSeek 改一个检索程序，留下 5 个提交，开发题上的准确率从 29% 一路涨到 60%。换没见过的题逐个复验，只有前 2 个真有用。去掉后 3 个，新题上的成绩几乎一样（+0.2 个百分点），多写的代码少了一半。

![5 个提交的复验结果](docs/audit.png)

自己跑一遍，不用密钥，几秒钟。需要 Python 3.11 以上和 [uv](https://docs.astral.sh/uv/)，支持 macOS 和 Linux（Linux 要先装 bubblewrap，并允许普通用户使用）：

```bash
git clone https://github.com/hydrogenccc/research-loop.git && cd research-loop
uv sync --locked
uv run --locked research-loop audit examples/audit_demo/plan.json origin/main..origin/audit-demo
uv run --locked research-loop-desk     # 在页面里看每个提交的区间和代码
```

[一页介绍](https://hydrogenccc.github.io/research-loop/)可以逐组点开全部真实记录。

## 标签靠得住吗

<!-- 数字来自 evaluation/AGENT_LOOPS.md -->
@@EVIDENCE@@

## 怎么用

写一份 `plan.json`，放在仓库根目录或包含这些代码的文件夹里。用 `editable` 指明允许修改哪些文件或文件夹，再给三条命令：

| 命令 | 做什么 | 谁写 |
|---|---|---|
| `prepare` | 出题，答案单独存放 | 你，锁定不让改 |
| `run` | 运行要改进的程序，输出答案 | AI 可以改 |
| `score` | 对照答案打分，最后一行输出 JSON | 你，锁定不让改 |

然后看你手上有什么：

```bash
research-loop audit plan.json main..agent    # 已经有一串 AI 写的提交：逐个复验
research-loop explore plan.json              # 还没有：让 AI 自己找改进，再复验
research-loop diff --proven <编号>           # 取出只含真有用改动的补丁
```

三个示例可以照着改：

- [`audit_demo`](examples/audit_demo)：复验检索程序的提交，不用密钥。
- [`agent_demo`](examples/agent_demo)：改进一个会问大模型的客服意图识别智能体。
- [`explore_demo`](examples/explore_demo)：改进一段训练代码，也可以换成开源编码智能体 Aider 来改。

装进你自己的 Python 环境：`uv pip install git+https://github.com/hydrogenccc/research-loop`。

### 让每个 PR 自动复验

AI 直接提 PR 时，在仓库里加一个 `.github/workflows/audit.yml`，结果会写进这次运行的摘要：

```yaml
on: pull_request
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
```

### 复验提交时发生了什么

1. 从 Git 里取出每个提交的代码，在隔离环境里答同样的、没见过的题。你的仓库不会被改动。
2. 相邻两版逐题比较。每加一批题看一次，有结论就停，看不到希望也停。所有结论同时成立的把握是 95%。
3. 去掉没证实的提交，做成精简版，换一批新题，和原来的、全部留下的各比一次。
4. 报告写明每个提交的差距、区间和费用变化，由你决定用哪一版。

- **提交缠在一起**：几个提交常常改到同一处，程序没法单独去掉其中一个。加 `--untangle` 可以让模型来拆，会把代码发给它；拆出来的照样换新题检验。
- **出多少题**：要认出 12 个百分点的提升大约要 240 道题，8 个百分点要 560 道，5 个百分点要 1100 道（[模拟](evaluation/ITEM_SIM.md)，八成把握）。
- **看不出的想再查**：多备些题，把计划里的 `test_seeds` 调大，再跑一次。前面的题接着用，问过模型的不再花钱，结论仍然有效。加得太少、还是看不到希望的，它照样会提前停。

### 要改的是会问模型的智能体

在计划里写明模型，代码就能通过一个小窗口问它，用法和 OpenAI 的接口一样：

```json
"model": {"name": "deepseek-flash", "calls": 100, "prices": {"input": 2, "cached": 0.04, "output": 8}, "budget": 5},
"by_item": true
```

- **密钥不给它**：放在 `RESEARCH_MODEL_ENV` 指向的 `.env` 里，由外面的程序代问。模型换不了，每次运行最多问 `calls` 次。
- **花费有上限**：花到 `budget` 就停，跑完的都留着，`resume --budget` 可以接着跑。
- **省钱**：几版代码答同一批题时，一模一样的提问只真的问一次。
- **`by_item`**：每道题各答各的、互不影响时才能写。`score` 要多输出 `items`，也就是每道题的得分。

### 要改的是训练代码

训练一次会同时影响所有题，所以不写 `by_item`，改按随机种子复验：先用 3 个种子快速挑选，再换新种子证实，最后打开封存的测试集，只开一次。

### 让 AI 自己找改进

默认用 DeepSeek 提想法：复制 `.env.example` 为 `.env` 填好，再运行 `export RESEARCH_MODEL_ENV="$PWD/.env"`。也可以在计划里写 `"agent": ["命令", "参数"]`，换成你自己的编码智能体，已用 Aider 0.86.2 跑通。

- **会发出去什么**：允许修改的代码、计划里的说明、每个想法的结果和报错，以及打分程序写的 `notes`（开发题的错例）。复验用的题不会发出去。
- **断了接着跑**：`research-loop resume <编号>`，跑过的和问过的都不重复。

### 隔离

AI 写的代码不能联网、不能读你的文件和答案、不能启动别的程序。没有隔离环境时会拒绝运行。外部编码智能体自己要联网，所以以你的权限运行，只是看不到题目所在的文件夹和 Git 历史。

## 没有解决的

- **不保证分数最高。** 题不够多时，小改进会标成“看不出”，精简版会把它们一起去掉。只想冲分不需要它；改动要长期保留、写进报告时才值得用。
- **题是你出的。** 数据划分有没有泄漏，它查不出来。同一批题反复用来复验会失效，它会写明用过几次，但不会拦。
- **只在小任务上验证过。** 没有试过大模型训练和 GPU，改代码的只试过 DeepSeek 和 Aider。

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

真实对照要下载数据、用 DeepSeek，收费，做法写在 `evaluation/agent_loops.py` 和 `explore_real.py` 开头。

## 许可证

代码用 [MIT 许可证](LICENSE)。示例数据 `questions.csv` 来自 [Banking77](https://github.com/PolyAI-LDN/task-specific-datasets)，作者 PolyAI，许可证是 CC BY 4.0。
