"""用 rag.search.Search 逐条查找。锁定不让改。"""

import json
import sys
from pathlib import Path

from rag.search import Search

data = json.loads(Path(sys.argv[1], "data.json").read_text(encoding="utf-8"))
search, found = Search(data["docs"]), []
for question in data["questions"]:
    try:
        found.append(int(search.find(question)))
    except Exception:  # 一条出错只算这一条找错
        found.append(None)
Path(sys.argv[2], "found.json").write_text(json.dumps(found), encoding="utf-8")
