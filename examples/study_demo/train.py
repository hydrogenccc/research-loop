"""一个真的会训练的小例子：逻辑回归，比较带动量和不带动量的 SGD。只用标准库，约 0.1 秒一次。"""

import argparse
import json
import math
import random

parser = argparse.ArgumentParser()
parser.add_argument("--method", choices=["momentum", "sgd"], required=True)
parser.add_argument("--seed", type=int, required=True)
args = parser.parse_args()

rng = random.Random(args.seed)
SIZE = 20
truth = [rng.gauss(0, 1) for _ in range(SIZE)]


def sample(n):
    rows = []
    for _ in range(n):
        x = [rng.gauss(0, 1) for _ in range(SIZE)]
        rows.append((x, int(sum(a * b for a, b in zip(truth, x)) + rng.gauss(0, 1.5) > 0)))
    return rows


train, test = sample(200), sample(500)
weights, speed = [0.0] * SIZE, [0.0] * SIZE
beta = 0.9 if args.method == "momentum" else 0.0
for epoch in range(2):
    rng.shuffle(train)
    for x, y in train:
        error = 1 / (1 + math.exp(-sum(w * v for w, v in zip(weights, x)))) - y
        for i, v in enumerate(x):
            speed[i] = beta * speed[i] + error * v
            weights[i] -= 0.002 * speed[i]
right = sum((sum(w * v for w, v in zip(weights, x)) > 0) == bool(y) for x, y in test)
print(json.dumps({"accuracy": right / len(test)}))
