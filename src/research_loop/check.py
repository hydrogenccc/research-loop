"""检查“A 比 B 好”能否被一组实验记录支持。只用标准库，不联网，不调用模型。

判定分三种：成立、证据不足、不成立。规则都写在 judge() 和 stress() 里。
"""

from __future__ import annotations

import csv
import hashlib
import json
import math
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from statistics import mean, stdev, variance

from research_loop.logs import compare_logs

HOLDS, UNCLEAR, REFUTED = "成立", "证据不足", "不成立"
MIN_SEEDS = 3
ALIASES = {
    "method": ("method", "model", "variant", "algorithm", "name"),
    "seed": ("seed", "random_seed", "random_state"),
    "dataset": ("dataset", "task", "benchmark"),
    "status": ("status", "state"),
}
FAILED = {"failed", "fail", "error", "crashed", "oom", "timeout", "killed", "running", "失败"}
NESTED = ("config", "params", "metrics", "results", "summary")
# 名字里含有这些词的配置，数值不同就可能让对比不公平。
BUDGET = ("epoch", "step", "iteration", "budget", "trial", "train_size", "n_train", "max_time",
          "time_limit", "tokens")


class CheckError(ValueError):
    """输入不完整或有歧义，需要用户修改命令或记录。"""


@dataclass
class Run:
    method: str
    seed: str | None
    dataset: str
    value: float | None
    source: str
    problem: str = ""
    fields: dict[str, str] = field(default_factory=dict, repr=False)


@dataclass
class Comparison:
    """一个数据集上的对比。diff 为正表示 A 更好，已按指标方向换算。"""
    dataset: str
    verdict: str
    reason: str
    diff: float | None = None
    low: float | None = None
    high: float | None = None
    n_a: int = 0
    n_b: int = 0
    paired: bool = False
    notes: list[str] = field(default_factory=list)
    next_steps: list[str] = field(default_factory=list)
    runs: list[Run] = field(default_factory=list)


@dataclass
class Report:
    claim: str
    better: str
    worse: str
    metric: str
    lower_is_better: bool
    verdict: str
    comparisons: list[Comparison]
    problems: list[str]
    notes: list[str]
    files: list[dict]
    looks: int = 1

    @property
    def clean(self):
        return self.verdict == HOLDS and not self.problems

    @property
    def level(self):
        """区间的置信水平，比如 95 或 98.75。"""
        return round(100 - 5 / self.looks, 2)

    @property
    def summary(self):
        """有多个数据集时的一句总结。"""
        if len(self.comparisons) < 2:
            return ""
        counts = [(sum(c.verdict == v for c in self.comparisons), v)
                  for v in (REFUTED, UNCLEAR, HOLDS)]
        return (f"{len(self.comparisons)} 个数据集里，"
                + "，".join(f"{n} 个{v}" for n, v in counts if n) + "。全部成立才算总体成立。")


# ---------- 读取记录 ----------

def _flatten(row):
    flat = {k: v for k, v in row.items() if not (k in NESTED and isinstance(v, dict))}
    for key in NESTED:
        if isinstance(row.get(key), dict):
            for name, value in row[key].items():
                flat.setdefault(name, value)
    return flat


def _rows(path):
    """逐条返回 (位置, 字段)。"""
    text = path.read_text(encoding="utf-8-sig")
    if path.suffix == ".csv":
        reader = csv.DictReader(text.splitlines())
        return [(f"{path.name}:{reader.line_num}", row) for row in reader]
    if path.suffix == ".jsonl":
        return [(f"{path.name}:{i}", json.loads(line))
                for i, line in enumerate(text.splitlines(), 1) if line.strip()]
    data = json.loads(text)
    if isinstance(data, list):
        return [(f"{path.name}[{i}]", row) for i, row in enumerate(data)]
    return [(path.name, data)]


def _pick(row, kind, columns):
    """按用户指定的列取值；没指定就按常见名字找，不分大小写。"""
    if kind in columns:
        names = [columns[kind]]
    else:
        lower = {str(k).lower(): k for k in row}
        names = [lower[name] for name in ALIASES[kind] if name in lower]
    for name in names:
        if row.get(name) not in (None, ""):
            return str(row[name]).strip()
    return None


def _number(value):
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def load(root, metric, columns=None):
    root, columns = Path(root), columns or {}
    if not root.exists():
        raise CheckError(f"找不到 {root}")
    paths = [root] if root.is_file() else sorted(
        p for p in root.rglob("*") if p.is_file() and p.suffix in (".csv", ".json", ".jsonl"))
    if not paths:
        raise CheckError(f"{root} 里没有 .csv、.json 或 .jsonl 文件")
    runs, files, skipped, numeric, seen = [], [], [], set(), False
    for path in paths:
        name = path.name if root.is_file() else str(path.relative_to(root))
        try:
            rows = _rows(path)
        except (json.JSONDecodeError, UnicodeDecodeError, csv.Error) as error:
            raise CheckError(f"{name} 读不出来：{error}") from error
        used = 0
        for where, row in rows:
            row = _flatten(row) if isinstance(row, dict) else {}
            method = _pick(row, "method", columns)
            if method is None:
                continue
            used += 1
            seen = seen or metric in row
            numeric |= {str(k) for k, v in row.items() if _number(v) is not None}
            value = _number(row.get(metric))
            status = (_pick(row, "status", columns) or "").lower()
            problem = ""
            if status in FAILED:
                value, problem = None, f"状态为 {status}"
            elif value is None:
                problem = f"没有有效的 {metric}（记录值：{row.get(metric)!r}）"
            source = where if root.is_file() else where.replace(path.name, name, 1)
            known = {n for kind, names in ALIASES.items() for n in names if kind not in columns}
            used_names = {metric, *columns.values()}
            fields = {str(k): str(v) for k, v in row.items()
                      if str(k).lower() not in known and k not in used_names
                      and v not in (None, "") and not isinstance(v, (dict, list))}
            runs.append(Run(method, _pick(row, "seed", columns), _pick(row, "dataset", columns) or "",
                            value, source, problem, fields))
        if used:
            files.append({"path": name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                          "runs": used})
        if used < len(rows) or not rows:
            skipped.append(f"{name}：{len(rows) - used} 条没有方法名，未使用")
    if not runs:
        raise CheckError("没有找到实验记录。每条记录需要方法名字段：" + (
            columns.get("method") or "、".join(ALIASES["method"]) + "，或用 --method-col 指定"))
    if not seen:
        options = sorted(numeric - set(ALIASES["seed"]))
        raise CheckError(f"记录里没有指标 {metric}。可用的数字字段：{'、'.join(options) or '无'}")
    return runs, files, skipped


def parse_claim(claim, methods):
    match = (re.fullmatch(r"\s*(.+?)\s*>\s*(.+?)\s*", claim)
             or re.fullmatch(r"\s*(.+?)\s*比\s*(.+?)\s*更?好\s*", claim))
    if not match:
        raise CheckError('结论请写成 "A > B" 或 "A 比 B 好"，两种写法都表示 A 更好')
    found = [_match_method(name, methods) for name in match.groups()]
    if found[0] == found[1]:
        raise CheckError("结论两边是同一个方法")
    return found


def _match_method(name, methods):
    if name in methods:
        return name
    close = [m for m in methods if m.lower() == name.lower()]
    if len(close) != 1:
        raise CheckError(f"记录里没有方法 {name}。现有：{'、'.join(sorted(methods))}")
    return close[0]


# ---------- 统计 ----------

def _t_cdf(t, df):
    """学生 t 分布，用不完全贝塔函数的连分式计算。"""
    if t == 0:
        return 0.5
    x, a, b = df / (df + t * t), df / 2, 0.5
    tail = _beta_inc(a, b, x) / 2
    return 1 - tail if t > 0 else tail


def _beta_inc(a, b, x):
    if x <= 0 or x >= 1:
        return 0.0 if x <= 0 else 1.0
    front = math.exp(math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b)
                     + a * math.log(x) + b * math.log1p(-x))
    if x > (a + 1) / (a + b + 2):
        return 1 - front * _beta_cf(b, a, 1 - x) / b
    return front * _beta_cf(a, b, x) / a


def _beta_cf(a, b, x):
    tiny = 1e-300
    c, d = 1.0, 1 - (a + b) * x / (a + 1)
    d = 1 / (d if abs(d) > tiny else tiny)
    h = d
    for m in range(1, 500):
        for num in (m * (b - m) * x / ((a + 2 * m - 1) * (a + 2 * m)),
                    -(a + m) * (a + b + m) * x / ((a + 2 * m) * (a + 2 * m + 1))):
            d = 1 + num * d
            d = 1 / (d if abs(d) > tiny else tiny)
            c = 1 + num / c
            c = c if abs(c) > tiny else tiny
            h *= d * c
        if abs(d * c - 1) < 1e-14:
            break
    return h


@lru_cache(maxsize=4096)
def t_quantile(p, df):
    low, high = 0.0, 1e4
    for _ in range(60):
        mid = (low + high) / 2
        low, high = (mid, high) if _t_cdf(mid, df) < p else (low, mid)
    return (low + high) / 2


def interval(a, b, paired, looks=1):
    """返回 A-B 的均值和区间。配对用差值，否则用 Welch。

    看一次用 95% 区间；计划看 looks 次时，每次把允许的错误率分成 looks 份。
    """
    if paired:
        diffs = [x - y for x, y in zip(a, b)]
        center, error, df = mean(diffs), stdev(diffs) / math.sqrt(len(diffs)), len(diffs) - 1
    else:
        va, vb = variance(a) / len(a), variance(b) / len(b)
        center, error = mean(a) - mean(b), math.sqrt(va + vb)
        df = ((va + vb) ** 2 / (va ** 2 / (len(a) - 1) + vb ** 2 / (len(b) - 1))
              if va + vb else len(a) + len(b) - 2)
    margin = t_quantile(1 - 0.025 / looks, df) * error
    return center, center - margin, center + margin


def seeds_needed(a, b, paired, limit=100):
    """假设真实差距和波动与目前观察到的一致，约八成把握得出结论所需的种子数。"""
    if paired:
        diffs = [x - y for x, y in zip(a, b)]
        effect, spread = mean(diffs), stdev(diffs)
    else:
        effect, spread = mean(a) - mean(b), math.sqrt(variance(a) + variance(b))
    if effect <= 0:
        return None
    for n in range(MIN_SEEDS, limit + 1):
        df = n - 1 if paired else 2 * (n - 1)
        if effect * math.sqrt(n) >= spread * (t_quantile(0.975, df) + t_quantile(0.8, df)):
            return n
    return None


# ---------- 判定 ----------

def _cells(runs):
    """按种子归组。没有种子的记录各自算一次独立运行。"""
    cells = {}
    for index, run in enumerate(runs):
        cells.setdefault(run.seed if run.seed is not None else f"#{index}", []).append(run)
    return cells


def _mixed_configs(runs):
    """找出把同一种子分成几种配置的字段：每个种子下取值都一样，而且不止一个值。

    指标会随种子变化，所以不会被当成配置。
    """
    groups = {}
    for run in runs:
        if run.seed is not None:
            groups.setdefault((run.dataset, run.seed), []).append(run)
    cells = list(groups.values())
    if len(cells) < 2 or min(map(len, cells)) < 2:
        return {}
    names = set.intersection(*(set(r.fields) for cell in cells for r in cell))
    mixed = {}
    for name in sorted(names):
        values = [sorted(r.fields[name] for r in cell) for cell in cells]
        if len(set(values[0])) > 1 and all(v == values[0] for v in values):
            mixed[name] = sorted(set(values[0]))
    return mixed


def _budget_gaps(runs, better, worse):
    """两个方法各自固定、彼此不同的预算类配置。"""
    arms = [[r for r in runs if r.method == m] for m in (better, worse)]
    gaps = []
    for name in sorted({k for r in runs for k in r.fields}):
        if not any(word in name.lower() for word in BUDGET):
            continue
        values = [{r.fields.get(name) for r in arm} for arm in arms]
        if all(len(v) == 1 and None not in v for v in values):
            a, b = (v.pop() for v in values)
            if a != b and (_number(a) is None or _number(a) != _number(b)):
                gaps.append(f"{name}（{better} 是 {a}，{worse} 是 {b}）")
    return gaps


def _align(a, b, seeded):
    common = [key for key in a if key in b]
    paired = seeded and (len(common) >= MIN_SEEDS or (bool(common) and set(a) == set(b)))
    if paired:
        return [a[k] for k in common], [b[k] for k in common], True
    return list(a.values()), list(b.values()), False


def judge(a, b, paired, looks=1):
    if min(len(a), len(b)) < MIN_SEEDS:
        return UNCLEAR, None
    result = interval(a, b, paired, looks)
    if result[1] > 0:
        return HOLDS, result
    return (REFUTED if result[2] < 0 else UNCLEAR), result


def stress(cells_a, cells_b, sign, seeded, looks=1):
    """对 A 最不利的口径：失败的运行和同种子重复运行都往不利于 A 的方向取值。"""
    valid = [sign * r.value for cell in (*cells_a.values(), *cells_b.values())
             for r in cell if r.value is not None]

    def fill(cells, choose):
        return {key: choose([sign * r.value for r in cell if r.value is not None] or valid)
                for key, cell in cells.items()}

    return judge(*_align(fill(cells_a, min), fill(cells_b, max), seeded), looks)[0]


def compare(runs, better, worse, dataset, sign, looks=1):
    chosen = [r for r in runs if r.dataset == dataset and r.method in (better, worse)]
    cells = {m: _cells([r for r in chosen if r.method == m]) for m in (better, worse)}
    seeded = all(r.seed is not None for r in chosen)
    values = {m: {key: mean([sign * r.value for r in cell if r.value is not None])
                  for key, cell in cells[m].items() if any(r.value is not None for r in cell)}
              for m in cells}
    a, b, paired = _align(values[better], values[worse], seeded)
    verdict, result = judge(a, b, paired, looks)
    out = Comparison(dataset, verdict, "", n_a=len(a), n_b=len(b), paired=paired, runs=chosen)
    if result:
        out.diff, out.low, out.high = result

    if min(len(a), len(b)) < MIN_SEEDS:
        out.reason = (f"有效运行太少：{better} {len(a)} 次，{worse} {len(b)} 次。"
                      f"少于 {MIN_SEEDS} 次时看不出差距是不是随机波动。")
        out.next_steps.append(f"两个方法用同一组种子，各跑到至少 {MIN_SEEDS} 次，建议 5 次。")
    elif verdict == HOLDS:
        out.reason = f"{better} 的平均优势大于种子带来的波动。"
    elif verdict == REFUTED:
        out.reason = f"记录显示的方向相反：{worse} 更好。"
        out.next_steps.append("撤回或改写这条结论。")
    elif out.diff <= 0:
        out.reason = f"{better} 的平均表现没有更好，差距也没有超出种子波动。"
        out.next_steps.append("现有记录不支持这条结论，先不要这样写。")
    else:
        out.reason = f"{better} 平均更好，但差距没有超出种子波动，可能只是运气。"
        needed = seeds_needed(a, b, paired)
        if needed:
            needed = max(needed, min(len(a), len(b)) + 1)
            out.next_steps.append(
                f"按目前的差距估算，每个方法共需约 {needed} 个种子。先定好总数，跑完再看结果，"
                "不要边跑边看、显著了就停。")
        else:
            out.next_steps.append("差距相对波动太小，补到 100 个种子也未必够。先想办法降低波动或扩大改进。")

    for method, arm in ((better, a), (worse, b)):
        if len(arm) >= 2 and len(set(arm)) == 1:
            out.verdict = UNCLEAR
            out.reason = f"{method} 的 {len(arm)} 次运行结果完全一样，无法估计随机波动。"
            out.next_steps = ["确认种子真的传进了训练代码。如果方法本来就没有随机性，"
                              "请改为更换数据划分来重复实验。"]
            break

    for method in (better, worse):
        failed = [r for r in chosen if r.method == method and r.value is None]
        if failed:
            out.notes.append(f"{method} 有 {len(failed)} 次运行没有有效结果："
                             + "；".join(f"{r.source}（{r.problem}）" for r in failed))
        repeats = [key for key, cell in cells[method].items() if len(cell) > 1]
        if repeats:
            out.notes.append(f"{method} 的种子 {'、'.join(repeats)} 跑了不止一次。"
                             "如果是调参或重跑，请说明选用哪一次的理由。")
    if seeded:
        only = {m: sorted(set(cells[m]) - set(cells[o]))
                for m, o in ((better, worse), (worse, better))}
        for method, seeds in only.items():
            if seeds:
                out.notes.append(f"种子 {'、'.join(seeds)} 只有 {method} 跑过"
                                 + ("，未计入配对比较。" if paired else "。"))
    else:
        out.notes.append("部分记录没有种子，按互相独立的运行处理。")

    if out.verdict == HOLDS and stress(
            cells[better], cells[worse], sign, seeded, looks) != HOLDS:
        out.verdict = UNCLEAR
        out.reason = (f"只看成功的运行，{better} 更好；但把失败或重复的运行按最不利情况计入，"
                      "结论就站不住了。")
        out.next_steps = ["补跑失败的种子，或说明失败与方法无关；重复运行的种子先定好取哪一次。"]
    return out


def _check_reported(reported, runs, sign):
    """报告里的数字应当是均值，而不是最好的一次。"""
    problems = []
    for method, text in reported.items():
        values = [r.value for r in runs if r.method == method and r.value is not None]
        if not values:
            problems.append(f"{method} 报告了 {text}，但没有任何有效运行。")
            continue
        try:
            number = float(text)
        except ValueError:
            raise CheckError(f"--reported 里 {method} 的值不是数字：{text}") from None
        decimals = len(text.partition(".")[2]) if "e" not in text.lower() else 12
        tolerance = 0.5 * 10 ** -decimals + 1e-12
        average = mean(values)
        best = max(values, key=lambda v: sign * v)
        if abs(number - average) <= tolerance:
            continue
        if abs(number - best) <= tolerance:
            problems.append(f"{method} 报告的 {text} 是 {len(values)} 次里最好的一次，"
                            f"均值是 {average:.4g}。应改报均值和波动。")
        else:
            problems.append(f"{method} 报告的 {text} 与记录对不上：均值 {average:.4g}，"
                            f"最好 {best:.4g}。")
    return problems


def _filter(runs, where):
    for name, wanted in where.items():
        present = {r.fields[name] for r in runs if name in r.fields}
        if not present:
            raise CheckError(f"--where 里的字段 {name} 不在记录里")
        match = {v for v in present
                 if v == wanted or (_number(v) is not None and _number(v) == _number(wanted))}
        if not match:
            raise CheckError(f"{name} 没有取值 {wanted}。现有：{'、'.join(sorted(present)[:10])}")
        runs = [r for r in runs if r.fields.get(name) in match]
    return runs


def check(root, claim, metric, lower_is_better=False, dataset=None, reported=None, where=None,
          columns=None, logs=None, looks=1):
    if isinstance(looks, bool) or not isinstance(looks, int) or looks < 1:
        raise CheckError("查看次数必须是正整数")
    runs, files, notes = load(root, metric, columns)
    if where:
        runs = _filter(runs, where)
        notes.append("只检查了 " + "、".join(f"{k}={v}" for k, v in where.items()) + " 的记录")
    methods = {r.method for r in runs}
    better, worse = parse_claim(claim, methods)
    relevant = [r for r in runs if r.method in (better, worse)]
    datasets = sorted({r.dataset for r in relevant})
    if dataset is not None:
        if dataset not in datasets:
            raise CheckError(f"没有数据集 {dataset}。现有：{'、'.join(filter(None, datasets)) or '未标注'}")
        if len(datasets) > 1:
            notes.append("只检查了 " + dataset + "，记录里还有："
                         + "、".join(d or "未标注" for d in datasets if d != dataset))
        datasets = [dataset]
    if reported and len(datasets) > 1:
        raise CheckError("有多个数据集时，请用 --dataset 指定报告数字对应哪一个")
    mixed = {m: _mixed_configs([r for r in runs if r.method == m]) for m in methods}
    for method in (better, worse):
        # 恰好不随种子变化的指标也会混进来，优先只提所有方法共有的字段。
        shared = {k: v for k, v in mixed[method].items() if all(k in m for m in mixed.values())}
        found = shared or mixed[method]
        if found:
            options = "；".join(f"{k} 有 {'、'.join(v[:6])}" for k, v in found.items())
            example = " ".join(f"--where {k}={v[0]}" for k, v in found.items())
            raise CheckError(f"{method} 的每个种子都包含几种配置，不能混在一起平均。{options}。"
                             f"请选定一种再检查，例如 {example}")
    sign = -1 if lower_is_better else 1
    comparisons = [compare(runs, better, worse, name, sign, looks) for name in datasets]
    comparisons.sort(key=lambda c: (REFUTED, UNCLEAR, HOLDS).index(c.verdict))
    verdicts = {c.verdict for c in comparisons}
    verdict = REFUTED if REFUTED in verdicts else UNCLEAR if UNCLEAR in verdicts else HOLDS
    reported = {_match_method(name, methods): text for name, text in (reported or {}).items()}
    problems = _check_reported(reported, [r for r in runs if r.dataset in datasets], sign)
    gaps = _budget_gaps([r for r in relevant if r.dataset in datasets], better, worse)
    if gaps:
        problems.append("训练预算不一样：" + "；".join(gaps) + "。差距可能来自预算，不是方法。")
    if logs:
        if not Path(logs).is_dir():
            raise CheckError(f"找不到日志文件夹 {logs}")
        found, remarks = compare_logs(logs, [r for r in runs if r.dataset in datasets],
                                      methods, (better, worse))
        problems += found
        notes += remarks
    others = sorted(methods - {better, worse})
    if others:
        tail = f" 等 {len(others)} 个" if len(others) > 5 else ""
        notes.append("记录里还有未参与这次对比的方法：" + "、".join(others[:5]) + tail)
    return Report(claim, better, worse, metric, lower_is_better, verdict, comparisons,
                  problems, notes, files, looks)
