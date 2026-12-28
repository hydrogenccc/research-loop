# 比较两种方法，检查已有的结果

这两个功能不需要 AI 改代码，适合手上已经有两种方法或一张结果表的时候。命令都在仓库文件夹里运行。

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

- **什么时候看结果是先定好的**：默认在 5、10、20、30 个种子时。边加种子边看、显著就停，会把假结论从 2.5% 推高到 12.3%（[模拟](../evaluation/STOPPING.md)）。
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

## 让智能体自己检查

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

## 评测

[可重复性检验](../evaluation/REPLICATION.md)用公开的真实记录：先用 5 个种子下结论，再用另外 5 个种子验证。只比平均值时，没能重复的结论有 63 条，工具拦下 62 条；它一共拦下 364 条，其中多数方向没错，只是证据还不够。这部分起作用的是显著性检验，不是本项目独有的能力。

[埋入问题的评测](../evaluation/RESULTS.md)用真实训练的分数加人为埋入的问题，共 30 个案例。它说明规则按设计工作，不代表在真实项目里的检出率。数据泄漏、预算不公平、悄悄删掉种子这三个案例都没查出来。用 `evaluation/build_cases.py` 可以重新生成案例。

写结论的评测用真实模型写了 30 份（结果是模拟的），逐稿记录在 `evaluation/writing_runs.json`。常见的错是漏写失败的运行，改稿后都补上了。样本很小，只能说明核对有用，不能说明模型写得有多准。
