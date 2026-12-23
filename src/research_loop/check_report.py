"""把检查结果写成终端文字、JSON 和一页可离线打开的 HTML。"""

from __future__ import annotations

from dataclasses import asdict
from html import escape

from research_loop.check import HOLDS, REFUTED

NOT_CHECKED = ("没有检查：数据泄漏、没写进记录的运行（给出 --logs 时会对照）、指标算得对不对、多次挑选数据集或指标。"
               "训练预算只有记在 epochs、steps 这类字段里才会比较。")
METHOD = ("均值差取双侧 95% 区间：种子能对上时按配对差值计算，否则用 Welch 方法。"
          "区间完全在有利一侧，并且把失败、重复运行按最不利情况计入后仍然如此，才判为成立。")
STYLE = """
:root{color-scheme:light}*{box-sizing:border-box}
body{margin:0;background:#fff;color:#1d1d1f;font:16px/1.65 -apple-system,"PingFang SC","Microsoft YaHei",sans-serif}
main{max-width:760px;margin:0 auto;padding:40px 20px 64px}
h1{font-size:26px;line-height:1.35;margin:4px 0 8px;overflow-wrap:anywhere}
h2{font-size:18px;margin:36px 0 8px}p{margin:6px 0}
.muted{color:#6e6e73;font-size:14px}.verdict{font-size:20px;font-weight:600}
.good{color:#1a7f37}.warn{color:#9a6700}.bad{color:#b42318}
.next{background:#f5f5f7;border-radius:8px;padding:12px 16px;margin:14px 0}
ul{margin:6px 0;padding-left:20px}svg{width:100%;height:auto;display:block;margin:12px 0}
.scroll{overflow-x:auto}table{border-collapse:collapse;width:100%;font-size:14px}
th,td{text-align:left;padding:7px 12px 7px 0;border-bottom:1px solid #e5e5ea;white-space:nowrap}
th{color:#6e6e73;font-weight:500}code{font-size:12px;overflow-wrap:anywhere;white-space:normal}
.hash{font-size:12px;overflow-wrap:anywhere}details{margin:12px 0}summary{cursor:pointer;color:#0066cc}
"""


def _tone(verdict):
    return {HOLDS: "good", REFUTED: "bad"}.get(verdict, "warn")


def _gap(item, better, level):
    if item.diff is None:
        return "运行次数不足，没有计算区间"
    way = "配对" if item.paired else "不配对"
    return (f"{better} 的优势 {item.diff:+.4g}，{level:g}% 区间 {item.low:+.4g} 至 {item.high:+.4g}"
            f"（{way}，{item.n_a} 对 {item.n_b} 次）")


def as_text(report):
    lines = [f"{report.verdict} · {report.claim}（{report.metric}，"
             f"{'越低越好' if report.lower_is_better else '越高越好'}）"]
    if report.summary:
        lines.append(report.summary)
    for item in report.comparisons:
        lines.append("")
        if item.dataset:
            lines.append(f"[{item.dataset}] {item.verdict}")
        lines += [item.reason, _gap(item, report.better, report.level)]
        lines += [f"  注意：{note}" for note in item.notes]
        lines += [f"  下一步：{step}" for step in item.next_steps]
    if report.problems:
        lines += ["", "需要先处理："] + [f"  {p}" for p in report.problems]
    if report.notes:
        lines += [""] + [f"说明：{note}" for note in report.notes]
    return "\n".join(lines + ["", NOT_CHECKED])


def as_dict(report):
    return asdict(report) | {"clean": report.clean, "level": report.level, "summary": report.summary, "not_checked": NOT_CHECKED}


def _chart(report, item):
    """每个点是一次有效运行，竖线是均值。"""
    arms = [(m, [r for r in item.runs if r.method == m and r.value is not None])
            for m in (report.better, report.worse)]
    values = [r.value for _, runs in arms for r in runs]
    if not values:
        return ""
    low, high = min(values), max(values)
    pad = (high - low) * 0.08 or abs(high) * 0.05 or 1
    low, high = low - pad, high + pad

    def x(value):
        return 20 + (value - low) / (high - low) * 680

    parts = []
    for index, (method, runs) in enumerate(arms):
        y, color = 48 + index * 64, ("#0066cc", "#6e6e73")[index]
        parts.append(f'<text x="20" y="{y - 20}" font-size="14" fill="#1d1d1f">{escape(method)}</text>'
                     f'<line x1="20" x2="700" y1="{y}" y2="{y}" stroke="#e5e5ea"/>')
        for run in runs:
            parts.append(f'<circle cx="{x(run.value):.1f}" cy="{y}" r="6" fill="{color}" '
                         f'fill-opacity=".55"><title>种子 {escape(str(run.seed))}：{run.value:g}'
                         '</title></circle>')
        if runs:
            center = x(sum(r.value for r in runs) / len(runs))
            parts.append(f'<line x1="{center:.1f}" x2="{center:.1f}" y1="{y - 13}" y2="{y + 13}" '
                         f'stroke="{color}" stroke-width="3"/>')
    parts.append(f'<text x="20" y="150" font-size="12" fill="#6e6e73">{low:.4g}</text>'
                 f'<text x="700" y="150" font-size="12" fill="#6e6e73" text-anchor="end">{high:.4g}</text>')
    return ('<svg viewBox="0 0 720 160" role="img" aria-label="每次运行的结果分布">'
            + "".join(parts) + '</svg><p class="muted">每个点是一次运行，竖线是均值。</p>')


def _bullets(items):
    return "<ul>" + "".join(f"<li>{escape(i)}</li>" for i in items) + "</ul>" if items else ""


def as_html(report, created):
    sections = []
    for item in report.comparisons:
        rows = "".join(
            f"<tr><td>{escape(r.method)}</td><td>{escape(r.seed or '未记录')}</td>"
            f"<td>{f'{r.value:g}' if r.value is not None else escape(r.problem)}</td>"
            f"<td><code>{escape(r.source)}</code></td></tr>" for r in item.runs)
        title = (f'<h2>{escape(item.dataset)} · <span class="{_tone(item.verdict)}">'
                 f'{item.verdict}</span></h2>' if item.dataset else "")
        steps = (f'<div class="next"><strong>下一步</strong>{_bullets(item.next_steps)}</div>'
                 if item.next_steps else "")
        notes = f"<p><strong>需要留意</strong></p>{_bullets(item.notes)}" if item.notes else ""
        sections.append(
            f"<section>{title}<p>{escape(item.reason)}</p>"
            f'<p class="muted">{escape(_gap(item, report.better, report.level))}</p>{_chart(report, item)}'
            f"{steps}{notes}<details><summary>查看 {len(item.runs)} 条原始记录</summary>"
            '<div class="scroll"><table><tr><th>方法</th><th>种子</th><th>结果</th><th>位置</th></tr>'
            f"{rows}</table></div></details></section>")
    problems = f"<h2>需要先处理</h2>{_bullets(report.problems)}" if report.problems else ""
    notes = f"<h2>说明</h2>{_bullets(report.notes)}" if report.notes else ""
    files = _bullets([f"{f['path']} · {f['runs']} 条 · SHA-256 {f['sha256']}" for f in report.files])
    direction = "越低越好" if report.lower_is_better else "越高越好"
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(report.verdict)} · {escape(report.claim)}</title><style>{STYLE}</style></head>
<body><main>
<p class="verdict {_tone(report.verdict)}">{report.verdict}</p>
<h1>{escape(report.claim)}</h1>
<p class="muted">{escape(report.metric)}，{direction} · {escape(created)}</p>
{f'<p>{escape(report.summary)}</p>' if report.summary else ''}
{problems}{''.join(sections)}{notes}
<h2>怎么判断的</h2><p>{METHOD}</p><p>{NOT_CHECKED}</p>
<details><summary>输入文件指纹</summary><div class="hash">{files}</div></details>
</main></body></html>
"""
