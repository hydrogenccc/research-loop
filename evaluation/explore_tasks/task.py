"""两个真实数据任务共用的出题和打分。

每次探索（rep）只拿到 1200 行：dev 每个种子把它重新分成训练和验证各一半。test 用另外 3000 行考。
truth 是裁判：训练集和考题都来自智能体从没接触过的剩余数据，只在评测时用。
"""

import json
import sys
from pathlib import Path

import numpy as np

DATA = Path(__file__).resolve().parents[2] / "data" / "eval"
POOL, HALF = 1200, 600


def prepare(name, rep, split, seed, input_dir, answer_dir):
    x, y = np.load(DATA / f"{name}_x.npy", mmap_mode="r"), np.load(DATA / f"{name}_y.npy", mmap_mode="r")
    order = np.random.RandomState(1000 + int(rep)).permutation(len(y))
    pool, test, rest = order[:POOL], order[POOL:POOL + 3000], order[POOL + 3000:]
    rng = np.random.RandomState(int(seed))
    if split == "truth":
        chosen = rng.choice(rest, HALF + 4000, replace=False)
        train, exam = chosen[:HALF], chosen[HALF:]
    else:
        shuffled = rng.permutation(pool)
        train, exam = shuffled[:HALF], shuffled[HALF:] if split == "dev" else test
    np.savez(Path(input_dir) / "data.npz", x_train=x[train], y_train=y[train], x_eval=x[exam])
    np.save(Path(answer_dir) / "y.npy", y[exam])


def score(answer_dir, output_dir):
    truth, guess = np.load(Path(answer_dir) / "y.npy"), np.load(Path(output_dir) / "pred.npy", allow_pickle=False)
    if guess.shape != truth.shape or not np.isfinite(guess).all():
        sys.exit(f"pred.npy 的形状应为 {truth.shape}，且不能有空值")
    print(json.dumps({"accuracy": float((guess == truth).mean()), "mae": float(np.abs(guess - truth).mean())}))


{"prepare": prepare, "score": score}[sys.argv[1]](*sys.argv[2:])
