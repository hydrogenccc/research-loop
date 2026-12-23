# Research Loop Lab

先读[中文架构与验收路线](docs/ARCHITECTURE.zh-CN.md)。用 Python 3.11 和 uv 从仓库根目录运行。

```bash
uv sync --locked
export RESEARCH_MODEL_ENV="$PWD/../LightRAG-Research/extensions/research/.env"
uv run --locked research-loop-agent 'Girvan 和 Newman 的空手道俱乐部分群中，动态重算边介数是否改变错分人数？'
uv run --locked research-loop-karate
uv run --locked research-loop-karate --predict
uv run --locked python -m unittest discover -s tests
```

自动流程需要 `DEEPSEEK_MODEL` 与 `DEEPSEEK_API_KEY`，先用 OpenAlex 检索，遇到限流时明确记录并切换到 Crossref。它从论文摘录中标注正反证据，模型选实验并预先登记可证伪预测，程序独立执行，失败时至多续一轮。结果保存在本地 SQLite。`research-loop-karate` 不调用模型，直接核对 arXiv 图注；加 `--predict` 会单独登记预测。

**Research Loop Lab** is an independent research workbench for turning scientific questions and data into inspectable, reproducible analysis decisions.

The first runnable task uses BLADE's `affairs` benchmark question and dataset. The standard-library analysis records an unadjusted comparison and an expert-specified logistic model. Two additional runs compare logistic and linear probability scales, then the expert binary outcome with an exploratory Poisson model over the recorded categories. These are observational associations, not causal estimates or a full BLADE evaluation.

See [product and architecture plan](docs/PRODUCT_ARCHITECTURE.md) and [technical research](docs/TECHNICAL_RESEARCH.md).

## Local development

Python 3.11 or later is the initial target. The journal uses SQLite. See `pyproject.toml` for workflow dependencies.

```bash
uv run --python 3.11 --with-editable . research-loop-web
```

Open `http://127.0.0.1:4173`. The demo seeds the BLADE affairs campaign in `data/research-loop.sqlite3`.

The page reruns the main analysis, effect-scale comparison, or outcome-definition comparison. Each run writes a JSON manifest and appends linked execution, analysis, and decision artifacts. “导出记录” downloads a Markdown report containing the campaign history and each artifact's structured content. Keep `data/` local because it contains the SQLite journal and run outputs. The CLI is also available:

```bash
python3 experiments/blade_affairs/run.py
```

The run manifest is written to `data/runs/` and can be replayed with `--source` to use a specific CSV.

Use `RESEARCH_LOOP_DB=/path/to/demo.sqlite3` to keep a temporary review session in a separate database. The browser page offers an export action for the current campaign's complete artifact history.

The command-line journal is also available:

```bash
research-loop create "Affairs analysis review" "How does the chosen outcome definition change the comparison?"
```

The `create` command prints a campaign ID. Artifacts can be added as JSON files with `research-loop add`; use `research-loop show <campaign-id>` to inspect the journal. By default, the SQLite file is `data/research-loop.sqlite3`.
## 本地工作台

```bash
export RESEARCH_MODEL_ENV="$PWD/../LightRAG-Research/extensions/research/.env"
RESEARCH_LOOP_PORT=4174 uv run --locked research-loop-web
```

访问 `http://127.0.0.1:4174`，点击「自动研究」。服务需先启动，运行中的进度可刷新查看。
当前自动实验范围限于空手道俱乐部网络划分和多项式反变量积分。其他问题会在无匹配实验时停止，并把限制写入日志。多篇证据的自动倾向标签仍需人工核验。

参见[中文架构与验收路线](docs/ARCHITECTURE.zh-CN.md)、[能力评测集](docs/RESEARCH_CAPABILITY_EVAL.zh-CN.md)和[文献模块说明](docs/LITERATURE_WORKFLOW.md)。
