import sys
from pathlib import Path

import numpy as np
from sklearn.ensemble import HistGradientBoostingRegressor

input_dir, output_dir, seed = Path(sys.argv[1]), Path(sys.argv[2]), int(sys.argv[3])
data = np.load(input_dir / "data.npz")
x_train, y_train, x_eval = data["x_train"], data["y_train"], data["x_eval"]

# 加州主要城市坐标（纬度、经度），用于构造到城市中心的距离特征
cities = np.array([
    [34.05, -118.24],  # 洛杉矶
    [37.77, -122.42],  # 旧金山
    [32.72, -117.16],  # 圣迭戈
    [37.34, -121.89],  # 圣何塞
    [38.58, -121.49],  # 萨克拉门托
])

def add_features(x):
    lon = x[:, 6:7]
    lat = x[:, 7:8]
    feats = [x]
    for c_lat, c_lon in cities:
        d = np.sqrt((lat - c_lat) ** 2 + (lon - c_lon) ** 2)
        feats.append(d)
    feats.append(lat * lon)
    feats.append(lat + lon)
    return np.hstack(feats)

x_train = add_features(x_train)
x_eval = add_features(x_eval)

model = HistGradientBoostingRegressor(
    max_iter=600,
    learning_rate=0.03,
    max_leaf_nodes=15,
    l2_regularization=0.0,
    early_stopping=False,
    random_state=seed,
)
model.fit(x_train, y_train)
np.save(output_dir / "pred.npy", model.predict(x_eval))
