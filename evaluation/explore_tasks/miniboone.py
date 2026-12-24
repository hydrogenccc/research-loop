import sys
from pathlib import Path

import numpy as np
from sklearn.ensemble import RandomForestClassifier

input_dir, output_dir, seed = Path(sys.argv[1]), Path(sys.argv[2]), int(sys.argv[3])
data = np.load(input_dir / "data.npz")
x_train, y_train, x_eval = data["x_train"], data["y_train"], data["x_eval"]

model = RandomForestClassifier(n_estimators=100, random_state=seed)
model.fit(x_train, y_train)
np.save(output_dir / "pred.npy", model.predict(x_eval))
