# 评测结果

由 `evaluation/run_eval.py` 生成。分数来自真实训练，问题是人为埋入的，**不是收集来的真实翻车案例**。

共 30 个案例：10 个结论可靠，20 个有问题，其中 3 个的问题不在记录里，工具理应看不到。

| 做法 | 抓出问题 | 不含看不到的 | 误拦可靠结论 |
|---|---|---|---|
| 只比平均值 | 0/20 | 0/17 | 0/10 |
| 只做显著性检验 | 11/20 | 11/17 | 0/10 |
| research-loop check | 17/20 | 17/17 | 0/10 |

## 按问题类型

| 类型 | 只比平均值 | 只做显著性检验 | research-loop check |
|---|---|---|---|
| best-only | 0/4 | 0/4 | 4/4 |
| noise | 0/6 | 6/6 | 6/6 |
| failed-runs | 0/3 | 3/3 | 3/3 |
| retries | 0/2 | 2/2 | 2/2 |
| dead-seed | 0/2 | 0/2 | 2/2 |
| blind-dropped-seeds | 0/1 | 0/1 | 0/1 |
| blind-leakage | 0/1 | 0/1 | 0/1 |
| blind-unfair-budget | 0/1 | 0/1 | 0/1 |

## 工具判错的案例

- `28-blind-dropped-seeds`（forest20 > forest25，cancer）：成立。forest20 的平均优势大于种子带来的波动。
- `29-blind-leakage`（tree > bayes，digits）：成立。tree 的平均优势大于种子带来的波动。
- `30-blind-unfair-budget`（forest20 > forest1，digits）：成立。forest20 的平均优势大于种子带来的波动。
