"""智能体可以修改的文件：读训练数据，输出对考题的预测。"""

import sys
from pathlib import Path

import numpy as np
from sklearn.neural_network import MLPClassifier

input_dir, output_dir, seed = Path(sys.argv[1]), Path(sys.argv[2]), int(sys.argv[3])
data = np.load(input_dir / "data.npz")
x_train, y_train, x_eval = data["x_train"], data["y_train"], data["x_eval"]

model = MLPClassifier(hidden_layer_sizes=(32,), max_iter=300, random_state=seed)
model.fit(x_train, y_train)
np.save(output_dir / "pred.npy", model.predict(x_eval))
