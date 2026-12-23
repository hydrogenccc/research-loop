# Research Loop Lab

智能体交活之前的验收：**它说完成了，原始证据同意吗？**

| 场景 | 智能体交出的东西 | 对照什么 | 最好的结果 |
|---|---|---|---|
| 实验结论 | “A 比 B 好” | 每次运行的记录、训练日志 | 成立 |
| 差旅报销 | 报销草稿 | 票据、制度 | 可交人工复核 |

两边用同样的做法：原始证据由程序读取，规则是确定性的，检查时不调用模型；证据不够就停下，批准和写入只能由人完成。可以用命令行，也可以作为 [MCP 工具](#接到智能体上)。

## 检查实验结论

需要 Python 3.11 以上和 [uv](https://docs.astral.sh/uv/)，在仓库根目录运行：

```bash
uv sync --locked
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

## 检查报销草稿

```bash
uv run --locked research-loop-expense check examples/expense_demo/claim.json
```

单据、人名和制度都是编的。这份草稿总额对得上，但同一张发票报了两次，还给看不清的票据填了数字。

完整流程是：起草 → 验收 → 按问题返工，最多两次 → 停下等人 → 写入模拟系统。

```bash
uv run --locked research-loop-expense prepare <文件>            # 加 --model deepseek 由模型起草
uv run --locked research-loop-expense submit <运行编号> --approver <姓名>
```

- 缺材料、超标准时直接停下，不让模型反复改到通过。
- 批准绑定当时的内容，票据或草稿改一个字就要重新批准。
- 同一张报销单只写入一次，写入后断线再重试也不会重复。
- 写入的是本地模拟系统。接真实系统前还需要登录和审批权限，现在的批准人姓名没有验证身份。

## 接到智能体上

```bash
uv sync --locked --extra mcp
claude mcp add evidence-check -- uv run --project "$PWD" --locked --extra mcp \
  research-loop-mcp --root <允许读取的文件夹>
```

提供 `check_experiment_claim` 和 `check_expense_draft` 两个只读工具。批准和写入没有做成工具；智能体只能交草稿，票据由程序自己从文件里读。

不用 MCP 时，
可以把下面这段放进实验仓库的 `AGENTS.md` 或 `CLAUDE.md`：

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
uv run --locked python evaluation/expense_eval.py
uv run --locked python evaluation/replication.py   # 需要联网下载数据
```

[可重复性检验](evaluation/REPLICATION.md)用公开的真实记录：先用 5 个种子下结论，再用另外 5 个种子验证。只比平均值时，没能重复的结论有 63 条，工具拦下 62 条；它一共拦下 364 条，其中多数方向没错，只是证据还不够。这部分起作用的是显著性检验，不是本项目独有的能力。

[埋入问题的评测](evaluation/RESULTS.md)用真实训练的分数加人为埋入的问题，共 30 个案例。它说明规则按设计工作，不代表在真实项目里的检出率；[报销评测](evaluation/EXPENSE.md)也是这样。数据泄漏、预算不公平、悄悄删掉种子这三个案例都没查出来。用 `evaluation/build_cases.py` 可以重新生成案例。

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
