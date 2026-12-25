# 示例：客服意图识别

判断客户的一句话属于 77 种意图里的哪一种，比如“卡丢了”“转账失败”。客服机器人和智能体先要分清意图，才知道下一步调用什么。

- `model.py`：智能体可以改的代码。
- `task.py`：出题和打分，锁定不让改。
- `questions.csv`：[Banking77](https://github.com/PolyAI-LDN/task-specific-datasets) 的测试部分，3080 条英文提问，作者 PolyAI，许可证 CC BY 4.0，内容未改动。
