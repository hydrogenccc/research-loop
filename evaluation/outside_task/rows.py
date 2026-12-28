"""逐行调用智能体写的 Solution.process。在隔离环境里运行。"""

import json
import sys
from pathlib import Path

from solution import Solution

solution, out = Solution(), []
for text in json.loads(Path(sys.argv[1], "transcripts.json").read_text(encoding="utf-8")):
    try:
        out.append(solution.process(text) or {})
    except Exception as error:  # 一行出错只算这一行没答对
        out.append({"error": str(error)[:200]})
Path(sys.argv[2], "answers.json").write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
