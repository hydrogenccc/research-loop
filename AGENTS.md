# Research Loop

先读 `README.md`，取舍和理由在 `docs/decisions/`。主线只有一条：AI 改出来的东西，只交给用户经得起复验的部分。

主线从 `explore.py` 开始读，它把下面几步串起来：

1. `plan.py` 读计划、锁定出题和打分的文件。`table.py` 把一张题目表换成出题、运行、打分三条命令，`table_run.py` 在隔离环境里逐题调用要改的函数。
2. 改动从哪来：`commits.py` 从 Git 取每一版代码（`audit`）；`search.py` 让 AI 提想法、涨了先留下（`explore`），`propose.py` 负责问它。`source.py` 找出代码还引用了哪些文件。
3. `prove.py` 逐个复验，去掉没证实的，先试精简版坏没坏，再换新题验它。`evidence.py` 按题算证据；训练代码按种子算，在 `prove_seeds.py`。
4. `lab.py` 记账：同一版代码在同一批题上只跑一次。`runner.py` 跑一次，`sandbox.py` 把代码关起来，`gate.py` 是里面问模型的唯一通道，对话、向量、重排都走它，`inside/sitecustomize.py` 让代码里写死的服务商地址也改走它，`trouble.py` 把报错换成人看得懂的话。
5. `view.py` 从记录算出给人看的结果，`summary.py` 把它写成 PR 里的表格。`study_cli.py` 是命令行，`desk.py` 和 `desk.html` 是工作台，`journal.py` 和 `record.py` 维护只追加的记录。

两个小工具和主线分开：`study.py` 把“A 比 B 好”跑成站得住的结论，`check.py` 检查现成的结果表，`check_report.py` 和 `mcp_server.py` 是它的报告和只读工具。

## 规则

- 跑什么、何时停、结论是什么由程序决定，模型只提想法、改代码、写文字。`decision` 记录只能由人写入。
- AI 写的代码只能经 `sandbox.py` 运行，看不到答案、打分程序和复验结果。外部智能体（计划里的 `agent`）用 `sandbox.hide` 藏起题目文件夹和 Git 历史。
- 改了隔离环境，就要等 GitHub 上的 Linux 测试通过再合并：Mac 上测不到 bubblewrap。
- 改动挑选或复验规则时重跑 `evaluation/explore_sim.py`，改动查看次数或停止规则时重跑 `evaluation/stopping.py`，改动按题复验的规则时重跑 `evaluation/item_sim.py` 和 `evaluation/outside.py table`。
- `audit` 默认不把代码发给任何模型，只有用户加了 `--untangle` 才可以。
- 新增检查项时同时补能触发和不能触发它的测试，并更新报告里的“没有检查”。
- 评测结果全部公布，包括没赢的。`docs/index.html` 里的数据由 `evaluation/agent_loops.py table` 写入，不要手改数字。
- `audit-demo` 分支上是真实对照里 DeepSeek 的提交，README 和自动测试都在用，不要改写。
- 密钥、模型回复、运行记录和没有核实许可的数据不进 Git。
- 不加没有用到的抽象、重试和静默兜底，失败要在发生的地方露出来。
- 页面沿用现有样式，用户内容一律用 DOM 文字接口显示。

测试：`uv run --locked --extra mcp python -m unittest discover -s tests`。推送前还要跑 `.github/workflows/test.yml` 里的五个评测脚本，它们直接用到 `view.py` 和 `lab.py`，改别处也可能弄坏。
