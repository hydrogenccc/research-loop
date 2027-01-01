# Research Loop

先读 `README.md`，理由在 `docs/DESIGN.md`。主线只有一条：AI 改完一个智能体，换它没见过的题重考，回答三个问题：整体真的变好了吗，哪几处真有用，停在哪一版就够了。

从 `audit.py` 开始读，它把下面几步串起来：

1. `plan.py` 读计划、锁定考卷（出题和打分用到的文件）。`table.py` 把一张题目表换成出题、运行、打分三条命令，`table_run.py` 在隔离环境里逐题调用答题的函数。
2. `commits.py` 从 Git 取出每一版代码，拒绝被提交改过的考卷。`source.py` 找出代码还引用了哪些文件。
3. `runner.py` 让一版代码答一批题，`sandbox.py` 把它关起来，`gate.py` 是里面问模型、用工具的唯一通道（`services.py` 是地址、密钥和单价，`formats.py` 是三种对话接口的差别，`inside/sitecustomize.py` 让写死的地址也改走窗口），`trouble.py` 把报错换成人看得懂的话。
4. `judge.py` 回答三个问题，`evidence.py` 算一次比较的证据。这两个只管判断，不管代码怎么跑。
5. `store.py` 存跑过的结果、问过的回答、花费，和同一批题考过几次。`report.py` 写报告，`cli.py` 是命令行。

## 规则

- 文字一律讲人话：不用没解释过的术语，用户看不懂就等于没做。
- AI 写的代码只能经 `sandbox.py` 运行，看不到答案和打分程序。改了隔离环境，要等 GitHub 上的 Linux 测试通过再合并：Mac 上测不到 bubblewrap。
- 模型不参与判断。结论只由 `judge.py` 里写定的规则得出。
- 改动 `judge.py`、`evidence.py` 时重跑 `evaluation/choices.py` 和 `evaluation/simulate.py`，并更新它们生成的说明。
- 看着记录定下的规则，不能再拿同一批记录当验证。要验证，先把做法和判断标准提交到 Git，再跑新的。结果全部公布，包括没赢的。
- `audit-demo`、`rag-demo` 两个分支上是 DeepSeek 写的真实提交，首页、示例和自动测试都在用，不要改写。
- 密钥、模型的回答、运行记录和没有核实许可的数据不进 Git。
- 不加没有用到的抽象、重试和静默兜底，失败要在发生的地方露出来。

测试：`uv run --locked python -m unittest discover -s tests`。
