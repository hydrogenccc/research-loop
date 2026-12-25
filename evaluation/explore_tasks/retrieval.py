import json
import sys
from pathlib import Path

import numpy as np
from sklearn.feature_extraction.text import TfidfVectorizer

input_dir, output_dir, seed = Path(sys.argv[1]), Path(sys.argv[2]), int(sys.argv[3])
data = json.loads((input_dir / "data.json").read_text(encoding="utf-8"))

vectorizer = TfidfVectorizer()
passages = vectorizer.fit_transform(data["passages"])
scores = (vectorizer.transform(data["x_eval"]) @ passages.T).toarray()
top = np.argsort(-scores, axis=1, kind="stable")[:, :10]
(output_dir / "pred.json").write_text(json.dumps(top.tolist()), encoding="utf-8")
