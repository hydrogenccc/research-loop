# Research Loop Lab

**Research Loop Lab** is an independent research workbench for turning scientific questions and data into inspectable, reproducible analysis decisions.

The first runnable task uses BLADE's `affairs` benchmark question and dataset. The standard-library analysis records an unadjusted comparison and an expert-specified logistic model. Two additional runs compare logistic and linear probability scales, then the expert binary outcome with an exploratory Poisson model over the recorded categories. These are observational associations, not causal estimates or a full BLADE evaluation.

See [product and architecture plan](docs/PRODUCT_ARCHITECTURE.md) and [technical research](docs/TECHNICAL_RESEARCH.md).

## Local development

Python 3.11 or later is the initial target. The local demo uses Python's standard library and SQLite, with a small dependency-free browser interface.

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
