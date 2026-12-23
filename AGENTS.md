# Research Loop Lab

Build a research workflow that connects a research question to traceable evidence, falsifiable hypotheses, a runnable experiment, analysis, and a recorded decision. Product details and architecture choices live in `docs/`.

## Current direction

产品主线是 `research-loop check`：判断实验记录是否支持“A 比 B 好”。`check.py` 读取记录并判定，`check_report.py` 输出文字、JSON 和 HTML。两者只用标准库，不联网、不调用模型。第二个场景是差旅报销：`expense.py` 验收草稿，`expense_agent.py` 管起草、返工、批准和写入，`mcp_server.py` 把两种检查做成只读工具。批准和写入不得做成智能体能调用的工具。新增检查项时要同时补能触发和不能触发它的测试，并更新报告里的“没有检查”。理由和取舍见 `docs/decisions/0004-claim-check.md` 和 `0005-agent-acceptance.md`。下面的工作台和两个内置实验只作测试样例，不再扩展。`decision` 记录只能由人写入。

## Current implementation

先读 `docs/ARCHITECTURE.zh-CN.md`。`autonomous.py` 编排限两轮闭环，`literature.py` 检索并记录逐段证据，`agent.py` 提供反变量实验，`karate.py` 核对论文图 4，`record.py` 维护追加链。修改实验时用简短中文解释编号转换、评分口径和研究假设。用 `uv run --locked python -m unittest discover -s tests` 检查结果。

- `src/research_loop/campaign.py` defines the small set of campaign stages and artifact value object.
- `src/research_loop/journal.py` stores campaigns and append-only JSON artifacts in SQLite.
- `src/research_loop/server.py` serves the local browser workbench and journal API.
- `web/index.html`, `web/styles.css`, and `web/app.js` implement the dependency-free research workspace.
- Run the local UI with `uv run --python 3.11 --with-editable . research-loop-web`.
- The journal is local demo infrastructure. Do not describe its preparation check as environment detection or a scientific experiment.

Keep browser changes within the existing visual language: white work area, pale gray selected or grouped surfaces, restrained blue links, system fonts, and no decorative gradients or card shadows. Keep each research artifact visible and editable. Use DOM text APIs for user-provided content.

- Keep product work in this repository. The expense scenario uses only synthetic documents and policy. Never import company code, documents, field mappings, or credentials.
- Inspect existing code and data before adding a framework. Prefer explicit, small modules with current callers.
- Keep source papers, private datasets, credentials, model responses, and runtime databases outside Git unless their license and intended distribution are verified.
- Distinguish observed evidence, model interpretation, deterministic calculation, and human decision.
- Do not claim a paper was reproduced unless its method, inputs, conditions, and reported outputs were checked against the source.
- Avoid speculative abstractions, generic registries, retries, and silent fallbacks. Surface failures where they occur.
- Use primary sources for framework and research claims. Record publication date, license, and verification status for datasets.
