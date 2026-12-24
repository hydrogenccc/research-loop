"""出题和打分。智能体看不到这个文件，也改不了。

数据是 scikit-learn 自带的手写数字。固定留出 40% 作测试集，其余的每个种子重新划分训练和验证。
"""

import json
import sys
from pathlib import Path

import numpy as np
from sklearn.datasets import load_digits


def prepare(split, seed, input_dir, answer_dir):
    x, y = load_digits(return_X_y=True)
    order = np.random.RandomState(20261223).permutation(len(y))
    cut = int(len(y) * 0.6)
    pool, test = order[:cut], order[cut:]
    pool = np.random.RandomState(int(seed)).permutation(pool)
    train, rest = pool[:300], pool[300:]
    exam = rest if split == "dev" else test
    np.savez(Path(input_dir) / "data.npz", x_train=x[train], y_train=y[train], x_eval=x[exam])
    np.save(Path(answer_dir) / "y.npy", y[exam])


def score(answer_dir, output_dir):
    truth = np.load(Path(answer_dir) / "y.npy")
    guess = np.load(Path(output_dir) / "pred.npy", allow_pickle=False)
    if guess.shape != truth.shape:
        sys.exit(f"pred.npy 的形状应为 {truth.shape}，实际是 {guess.shape}")
    print(json.dumps({"accuracy": float((guess == truth).mean())}))


{"prepare": prepare, "score": score}[sys.argv[1]](*sys.argv[2:])
