"""智能体可以修改的文件：读训练数据，输出对考题的预测。"""

import json
import sys
from pathlib import Path

from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import make_pipeline

input_dir, output_dir, seed = Path(sys.argv[1]), Path(sys.argv[2]), int(sys.argv[3])
data = json.loads((input_dir / "data.json").read_text(encoding="utf-8"))

model = make_pipeline(TfidfVectorizer(), LogisticRegression(max_iter=1000, random_state=seed))
model.fit(data["x_train"], data["y_train"])
(output_dir / "pred.json").write_text(json.dumps(model.predict(data["x_eval"]).tolist()), encoding="utf-8")
