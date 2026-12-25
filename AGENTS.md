# Research Loop Lab

Build a research workflow that connects a research question to traceable evidence, falsifiable hypotheses, a runnable experiment, analysis, and a recorded decision. Product details and architecture choices live in `docs/`.

## Current direction

产品主线有两条：让智能体自己改代码找改进、只汇报经得起复验的（`explore.py`），以及把“A 比 B 好”跑成站得住的结论（`study.py`）。`explore.py` 里模型只提想法和改代码，它的代码只能经 `sandbox.py` 运行；不要让它看到答案、打分程序或测试集结果。外部智能体（计划里的 `agent`）用 `sandbox.hide` 藏起题目文件夹和 Git 历史。`docs/intro.html` 里的数据是一次真实运行的记录，不要手改数字。改动挑选或复验规则时要重跑 `evaluation/explore_sim.py`。`study.py` 登记计划、分批运行、写结论并等人确认，`study_cli.py` 是命令行，`desk.py` 和 `web/desk.html` 是工作台。判断规则都在 `check.py`，`check_report.py` 输出报告，两者只用标准库、不联网、不调用模型。`mcp_server.py` 把检查做成只读工具。跑什么、何时停、结论是什么由程序决定，模型只写文字。改动查看次数或停止规则时要重跑 `evaluation/stopping.py`。新增检查项时要同时补能触发和不能触发它的测试，并更新报告里的“没有检查”。理由和取舍见 `docs/decisions/0004-claim-check.md`、`0005-study-loop.md` 和 `0006-explore.md`。下面的旧工作台（`server.py`）和两个内置实验只作测试样例，不再扩展。`decision` 记录只能由人写入。

## Current implementation

先读 `docs/ARCHITECTURE.zh-CN.md`。`autonomous.py` 编排限两轮闭环，`literature.py` 检索并记录逐段证据，`agent.py` 提供反变量实验，`karate.py` 核对论文图 4，`record.py` 维护追加链。修改实验时用简短中文解释编号转换、评分口径和研究假设。用 `uv run --locked python -m unittest discover -s tests` 检查结果。

- `src/research_loop/campaign.py` defines the small set of campaign stages and artifact value object.
- `src/research_loop/journal.py` stores campaigns and append-only JSON artifacts in SQLite.
- `src/research_loop/server.py` serves the local browser workbench and journal API.
- `web/index.html`, `web/styles.css`, and `web/app.js` implement the dependency-free research workspace.
- Run the local UI with `uv run --python 3.11 --with-editable . research-loop-web`.
- The journal is local demo infrastructure. Do not describe its preparation check as environment detection or a scientific experiment.

Keep browser changes within the existing visual language: white work area, pale gray selected or grouped surfaces, restrained blue links, system fonts, and no decorative gradients or card shadows. Keep each research artifact visible and editable. Use DOM text APIs for user-provided content.

- Keep this repository about research. Do not add unrelated business scenarios, and never import company code or documents.
- Inspect existing code and data before adding a framework. Prefer explicit, small modules with current callers.
- Keep source papers, private datasets, credentials, model responses, and runtime databases outside Git unless their license and intended distribution are verified.
- Distinguish observed evidence, model interpretation, deterministic calculation, and human decision.
- Do not claim a paper was reproduced unless its method, inputs, conditions, and reported outputs were checked against the source.
- Avoid speculative abstractions, generic registries, retries, and silent fallbacks. Surface failures where they occur.
- Use primary sources for framework and research claims. Record publication date, license, and verification status for datasets.
