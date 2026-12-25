# Research Loop Lab

**让智能体整夜改代码、跑实验，早上只交给你经得起复验的改进。**

“改一次、跑一次、涨了就留”会把运气当成改进。这个项目换新种子复验，标明哪些改动真的有用。

- **标签靠得住**：三轮共 24 组真实对照里，“单独证实”的 40 个改动，在新数据上全部是真改进。后两轮用没用过的数据，做法事先登记。
- **不保证分数最高**：“每个想法跑 3 次、涨了就留”的最终成绩与它相当或更好，训练次数约为三分之一。只想冲分不需要它；改动要长期保留、写进报告时才值得用。

| 最近一轮，8 组 | 跑 1 次就留 | 跑 3 次就留 | 本项目单独证实 |
|---|---|---|---|
| 认定有效的改动 | 24 | 30 | 21 |
| 其中不是真改进 | 6 | 5 | 0 |
| 平均训练次数 | 10 | 29 | 89 |

任务是客服意图识别和检索（RAG 的第一步）。

![工作台里的一次探索](docs/desk.png)

图里是一次真实运行：开源编码智能体 Aider 改客服意图识别的代码，10 个想法先留下 5 个，换新种子后单独证实 4 个。没证实的那个多写了 25 行代码。[一页介绍](docs/intro.html)可以逐步回放，下载后用浏览器打开。

对照的完整结果：[意图识别和检索](evaluation/EXPLORE_AGENT.md)、[更早的两轮](evaluation/EXPLORE_HOLDOUT.md)（[第一轮](evaluation/EXPLORE_REAL.md)）、[模拟](evaluation/EXPLORE_SIM.md)。

需要 Python 3.11 以上和 [uv](https://docs.astral.sh/uv/)，在仓库根目录运行：

```bash
uv sync --locked --extra demo
uv run --locked research-loop run examples/study_demo/plan.json   # 比较两种方法，不用模型，约一秒
uv run --locked research-loop-desk                                # 在页面里看过程、确认结论
```

## 让智能体找改进

支持 macOS 和 Linux。Linux 要先安装 bubblewrap，并允许普通用户使用。默认用 DeepSeek 提想法：复制 `.env.example` 为 `.env` 填好，然后运行：

```bash
export RESEARCH_MODEL_ENV="$PWD/.env"
uv run --locked --extra demo research-loop explore examples/explore_demo/plan.json   # 客服意图识别，约三分钟
```

它会做这些事：

1. **提想法**：模型每次改一处代码，跑不起来可以修一次。
2. **快速挑选**：每个想法用同样的 3 个种子比较，更好就先留下，接着往上改。
3. **换新种子复验**：先证实整体更好，再标明哪些改动单独得到证实。
4. **打开封存的测试集**：只开一次，没通过就建议不采用。
5. **等你决定**：你的文件不会被改动，用 `research-loop diff <编号>` 取出补丁。不想带上末尾没证实的改动，就加 `--proven`。

**换成你自己的代码**：把它装进你平时训练用的 Python 环境（`uv pip install <这个仓库的路径>`），照着[示例](examples/explore_demo)写一份 `plan.json`，指明允许修改哪些文件，再给三条命令：

| 命令 | 做什么 | 谁写 |
|---|---|---|
| `prepare` | 按种子准备数据，答案单独存放 | 你，锁定不让改 |
| `run` | 训练并输出预测 | 智能体可以改 |
| `score` | 对照答案打分，最后一行输出 JSON | 你，锁定不让改 |

- **隔离**：模型的代码不能联网、不能读你的文件和答案、不能启动别的程序。没有隔离环境时会拒绝运行。
- **省训练次数**：不需要逐个标明哪些改动有用时，在计划里写 `"prove_each": false`，只复验整体，模拟里训练次数减半。
- **换成别的智能体**：在计划里写 `"agent": ["命令", "参数"]`。程序把当前代码放进临时文件夹，让它直接改；要求从标准输入给，也写在 `{prompt}` 指向的文件里。已用 Aider 0.86.2 跑通，照着[示例计划](examples/explore_demo/plan.aider.json)写就行，别的工具还没试过。
- **外部智能体能看到什么**：它要联网，所以以你的权限运行，没有完全隔离，但看不到计划所在的文件夹和 Git 历史。macOS 上要关掉它自带的沙箱，两层不能嵌套。
- **中断后接着跑**：`research-loop resume <编号>`，跑过的训练和问过的想法都不重复。
- **会发出去什么**：允许修改的代码、计划里的说明、每个想法的结果和报错会发给 DeepSeek 或你指定的智能体，数据文件不会。
- **没有解决的**：你写的数据划分有没有泄漏，它查不出来；对同一份测试集反复开新探索时，它会写明之前打开过几次，但不会拦。更多取舍见[决策记录](docs/decisions/0006-explore.md)。

## 比较两种方法

已经有两个方法要比时，不需要模型改代码：先登记计划，再分批跑，证据够了就停，不够就如实说不够。

把示例计划里的命令换成你自己的训练命令：

```json
{
  "question": "带动量的 SGD 是否更准？",
  "claim": "momentum > sgd",
  "metric": "accuracy",
  "lower_is_better": false,
  "command": ["python3", "train.py", "--method", "{method}", "--seed", "{seed}"],
  "first_seeds": 5,
  "max_seeds": 30,
  "timeout": 600
}
```

命令在计划所在的文件夹里运行，**没有隔离**，只运行你信得过的计划。训练程序最后一行输出 JSON，例如 `{"accuracy": 0.91}`。

- **什么时候看结果是先定好的**：默认在 5、10、20、30 个种子时。边加种子边看、显著就停，会把假结论从 2.5% 推高到 12.3%（[模拟](evaluation/STOPPING.md)）。
- **失败的运行会留下**：不重跑、不换种子，按最不利情况计入，结论里写明次数。
- **中断后可以接着跑**：`research-loop resume <编号>`，跑过的不重跑。编号用 `research-loop studies` 查。
- **结论可以让模型写**：加 `--model deepseek`。态度和数字都要对得上检查结果，三稿不对就改用固定句式。检查结果会发给 DeepSeek，代码和数据不会。
- **只有人能采用结论**：在页面里，或用 `research-loop decide`。

让模型写结论前，复制 `.env.example` 为 `.env` 填好，再运行 `export RESEARCH_MODEL_ENV="$PWD/.env"`。

## 检查已有的结果

实验已经跑完时，直接检查记录。原始记录由程序读取，规则是确定的，不调用模型。

```bash
uv run --locked research-loop check examples/check_demo/runs.csv \
  --claim "new > base" --metric accuracy \
  --reported new=0.885 --html report.html
```

示例数据是编的：`new` 平均高一点，但差距没超过种子波动，有一次运行失败，报告里还只写了最好的一次。

### 检查什么

- **种子波动**：均值差的 95% 区间是否完全在有利一侧。不够时估算还要多少个种子。
- **漏报**：失败、缺值和同种子重复运行都会列出位置，并按最不利情况重算一遍。
- **只报最好的一次**：用 `--reported 方法=数字` 核对你写进报告的数字。
- **种子没生效**：多次运行结果完全一样时会提醒。
- **配置混在一起**：同一种子下有几种配置时会停下来，请你用 `--where 字段=取值` 选定一种。
- **中途看过几次**：加种子时看过结果，就用 `--looks 次数` 如实填写，标准会相应变严。
- **预算不一样**：两个方法的 `epochs`、`steps` 这类字段不同时会指出来。
- **跑过却没上报**：用 `--logs 日志文件夹` 对照，找出有日志、但不在结果表里的运行。文件名或开头要写明方法名和种子，如 `new_seed3.log`。

**还没有检查**：数据泄漏、没留下日志的运行、指标算得对不对、多次挑选数据集或指标。预算差异只有写在记录里才看得到。“成立”只表示通过了上面几项。

### 记录格式

支持 CSV、JSON、JSONL，或放这些文件的文件夹。每条记录是一次运行：

| 字段 | 可用的名字 | 必需 |
|---|---|---|
| 方法 | `method`、`model`、`variant`、`algorithm`、`name` | 是 |
| 指标 | 任意，用 `--metric` 指定 | 是 |
| 种子 | `seed`、`random_seed`、`random_state` | 建议 |
| 数据集 | `dataset`、`task`、`benchmark` | 否，有多个时分别判断 |
| 状态 | `status`、`state`，如 `failed`、`oom` | 否 |

JSON 里的 `config`、`params`、`metrics`、`results`、`summary` 会自动展开一层。失败的运行也请留在记录里。

列名不一样时用 `--method-col`、`--seed-col`、`--dataset-col`、`--status-col` 指定。例如 W&B 导出的表里 `Name` 是运行名，方法在 `algo` 列，就加 `--method-col algo`。

`loss` 这类指标加 `--lower-is-better`；接入其他程序用 `--json`。退出码：0 成立且没有问题，1 有问题，2 输入需要修改。

## 接到智能体上

```bash
uv sync --locked --extra mcp
claude mcp add evidence-check -- uv run --project "$PWD" --locked --extra mcp \
  research-loop-mcp --root <允许读取的文件夹>
```

提供只读工具 `check_experiment_claim`。记录由程序自己从文件里读，不接受智能体转述。

不用 MCP 时，可以把下面这段放进实验仓库的 `AGENTS.md` 或 `CLAUDE.md`：

```text
写“A 比 B 好”之前，先运行：
research-loop check <结果文件> --claim "A > B" --metric <指标> --reported A=<要写的数字> --json
退出码不是 0 时，不要写成肯定的结论；把 reason、problems 和 next_steps 如实写进报告。
失败的运行也要留在结果文件里，不要删除或重新编号。
```

## 测试与评测

```bash
uv run --locked python -m unittest discover -s tests
uv run --locked python evaluation/run_eval.py
uv run --locked python evaluation/stopping.py
uv run --locked python evaluation/explore_sim.py
uv run --locked --extra demo python evaluation/explore_real.py run housing 0   # 先运行 data 下载数据；需要 DeepSeek，收费
uv run --locked python evaluation/replication.py   # 需要联网下载数据
uv run --locked python evaluation/writing_eval.py   # 需要 DeepSeek，收费
```

[可重复性检验](evaluation/REPLICATION.md)用公开的真实记录：先用 5 个种子下结论，再用另外 5 个种子验证。只比平均值时，没能重复的结论有 63 条，工具拦下 62 条；它一共拦下 364 条，其中多数方向没错，只是证据还不够。这部分起作用的是显著性检验，不是本项目独有的能力。

[埋入问题的评测](evaluation/RESULTS.md)用真实训练的分数加人为埋入的问题，共 30 个案例。它说明规则按设计工作，不代表在真实项目里的检出率。数据泄漏、预算不公平、悄悄删掉种子这三个案例都没查出来。用 `evaluation/build_cases.py` 可以重新生成案例。

写结论的评测用真实模型写了 30 份（结果是模拟的），逐稿记录在 `evaluation/writing_runs.json`。常见的错是漏写失败的运行，改稿后都补上了。样本很小，只能说明核对有用，不能说明模型写得有多准。

## 早期的研究工作台

仓库里还保留着最初的演示：空手道俱乐部分群、多项式反变量积分和 BLADE affairs 分析。它们现在只作测试样例，不再扩展。

```bash
# BLADE 演示需要的数据
git clone https://github.com/behavioral-data/BLADE references/blade
git -C references/blade checkout 6118fa8d5007b91aa8c91c518182db82446a4547

# “自动研究”需要 DeepSeek 配置
cp .env.example .env
export RESEARCH_MODEL_ENV="$PWD/.env"

uv run --locked research-loop-web   # http://127.0.0.1:4173
```

每次执行会记下代码提交、是否有未提交改动、Python 和依赖版本。数据库会拒绝修改和删除已有记录，这能防误改，防不了有意篡改。

背景见[中文架构与验收路线](docs/ARCHITECTURE.zh-CN.md)、[能力评测集](docs/RESEARCH_CAPABILITY_EVAL.zh-CN.md)和[文献模块说明](docs/LITERATURE_WORKFLOW.md)。
