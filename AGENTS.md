# Research Loop Lab

先读 `README.md`，取舍和理由在 `docs/decisions/`。

- `explore.py`：让智能体改代码找改进，只汇报经得起复验的。模型只提想法和改代码，它的代码只能经 `sandbox.py` 运行；不要让它看到答案、打分程序或测试集结果。外部智能体（计划里的 `agent`）用 `sandbox.hide` 藏起题目文件夹和 Git 历史。
- `study.py`：把“A 比 B 好”跑成站得住的结论，登记计划、分批运行、写结论、等人确认。
- `check.py`：所有判断规则，只用标准库，不联网，不调用模型。`check_report.py` 输出报告，`mcp_server.py` 把检查做成只读工具。
- `study_cli.py` 是命令行，`desk.py` 和同目录的 `desk.html` 是工作台，`journal.py` 和 `record.py` 维护只追加的记录。

## 规则

- 跑什么、何时停、结论是什么由程序决定，模型只写文字。`decision` 记录只能由人写入。
- 改动挑选或复验规则时重跑 `evaluation/explore_sim.py`，改动查看次数或停止规则时重跑 `evaluation/stopping.py`。
- 新增检查项时同时补能触发和不能触发它的测试，并更新报告里的“没有检查”。
- 评测结果全部公布，包括没赢的。`docs/intro.html` 里的数据是一次真实运行的记录，不要手改数字。
- 密钥、模型回复、运行记录和没有核实许可的数据不进 Git。
- 不加没有用到的抽象、重试和静默兜底，失败要在发生的地方露出来。
- 页面沿用现有样式，用户内容一律用 DOM 文字接口显示。

测试：`uv run --locked --extra mcp python -m unittest discover -s tests`
