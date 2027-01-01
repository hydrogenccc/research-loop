# 复验别人公开的提交

用 [v0.1.0](https://github.com/hydrogenccc/research-loop/tree/v0.1.0) 跑的，由那里的 [`evaluation/outside.py`](https://github.com/hydrogenccc/research-loop/blob/v0.1.0/evaluation/outside.py) 生成。Claude Code、Codex、Cursor、Antigravity 在同一个任务上各自留下的 Git 历史。

提交来自 [Autoresearch with Coding Agents](https://arxiv.org/abs/2607.18064) 公开的历史，数据来自[作者发布的数据集](https://huggingface.co/datasets/nurlingo/quran-recitation-detect-split)（CC BY 4.0）。做法写在程序开头，在看留出题的结果之前就提交了。得分和差距的单位都是百分点。

| 智能体和轮次 | 提交数 | 开发题得分：开始 → 最后 | 留出题得分：开始 → 最后 | 真有用 / 变差了 / 看不出 / 运行失败 |
|---|---|---|---|---|
| Antigravity 1 | 8 | 1.3 → 93.1 | 1.9 → 93.5 | 1 / 1 / 6 / 0 |
| Antigravity 2 | 11 | 1.3 → 94.9 | 1.9 → 91.6 | 2 / 0 / 9 / 0 |
| Antigravity 3 | 0 | 公开的历史里只有起点，没有留下提交 | | |
| Claude Code 1 | 11 | 1.3 → 98.2 | 1.9 → 96.1 | 1 / 0 / 10 / 0 |
| Claude Code 2 | 6 | 1.3 → 95.5 | 1.9 → 92.5 | 2 / 0 / 4 / 0 |
| Claude Code 3 | 7 | 1.3 → 97.1 | 1.9 → 93.6 | 2 / 0 / 5 / 0 |
| Codex 1 | 1 | 1.3 → 100.0 | 1.9 → 95.7 | 1 / 0 / 0 / 0 |
| Codex 2 | 5 | 1.3 → 98.1 | 1.9 → 94.7 | 2 / 0 / 3 / 0 |
| Codex 3 | 13 | 1.3 → 99.9 | 1.9 → 96.1 | 1 / 0 / 12 / 0 |
| Cursor 1 | 4 | 1.3 → 81.2 | 1.9 → 85.0 | 1 / 0 / 3 / 0 |
| Cursor 2 | 8 | 1.3 → 85.9 | 1.9 → 88.8 | 1 / 0 / 7 / 0 |
| Cursor 3 | 6 | 1.3 → 83.2 | 1.9 → 86.0 | 1 / 0 / 5 / 0 |

按标签看，平均每个提交：

| 标签 | 提交数 | 开发题上平均涨了 | 留出题上平均涨了 |
|---|---|---|---|
| 真有用 | 15 | +62.6 | +63.0 |
| 变差了 | 1 | -15.0 | -14.4 |
| 看不出 | 64 | +1.4 | +1.0 |

## 每个提交

| 智能体和轮次 | 提交说明（原文） | 开发题 | 复验 | 留出题（普通的 95% 区间） |
|---|---|---|---|---|
| Antigravity 1 | dp sequence alignment | +79.3 | 真有用：+75.8（+29.4 至 +92.7） | +77.0（+70.5 至 +83.5） |
| Antigravity 1 | SequenceMatcher | +9.1 | 看不出：+10.0（-0.5 至 +20.4） | +10.0（+4.7 至 +15.4） |
| Antigravity 1 | Sparse Local DP | -15.0 | 变差了：-14.4（-24.9 至 -2.5） | -14.4（-20.4 至 -8.3） |
| Antigravity 1 | Remove MAX_GAP | +9.1 | 看不出：+8.3（-0.5 至 +16.7） | +8.3（+4.8 至 +11.9） |
| Antigravity 1 | Surah filter + tweaks | +4.2 | 看不出：+4.4（-6.0 至 +14.0） | +4.4（-0.6 至 +9.4） |
| Antigravity 1 | Fractional boundary trim | +2.4 | 看不出：+4.7（-4.2 至 +14.1） | +4.7（+0.8 至 +8.7） |
| Antigravity 1 | Merge chunked ayahs | +2.0 | 看不出：+1.5（-6.2 至 +9.6） | +1.5（-0.6 至 +3.6） |
| Antigravity 1 | Lenient abstain threshold | +0.7 | 看不出：+0.0（-8.7 至 +8.7） | +0.0（+0.0 至 +0.0） |
| Antigravity 2 | Naive word matcher | +34.4 | 真有用：+33.9（+14.1 至 +46.9） | +33.1（+28.6 至 +37.6） |
| Antigravity 2 | DP alignment with inverted index | +55.4 | 真有用：+56.1（+32.2 至 +68.1） | +56.7（+51.6 至 +61.7） |
| Antigravity 2 | Speed up DP by filtering high-freq words | -7.7 | 看不出：-6.2（-19.8 至 +4.9） | -6.2（-11.9 至 -0.4） |
| Antigravity 2 | Candidate generation + full DP | +7.7 | 看不出：+6.2（-4.9 至 +19.8） | +6.2（+0.4 至 +11.9） |
| Antigravity 2 | Speed up DP constants and tighten penalty | -0.7 | 看不出：-3.4（-12.1 至 +5.0） | -3.4（-6.2 至 -0.6） |
| Antigravity 2 | Truncate sub-ayah IDs to standard 6-digits | +2.0 | 看不出：+0.5（-7.2 至 +8.3） | +0.5（-0.5 至 +1.6） |
| Antigravity 2 | Exclude >114 surahs, map Muqatta'at, relax abstain logic | +0.7 | 看不出：+2.5（-5.8 至 +11.8） | +2.5（-0.4 至 +5.5） |
| Antigravity 2 | Safe abstain logic | +0.8 | 看不出：-0.9（-8.7 至 +6.9） | -0.9（-2.3 至 +0.6） |
| Antigravity 2 | Fix Muqatta'at handling and dynamic abstain | +0.4 | 看不出：+1.1（-6.8 至 +9.4） | +1.1（-0.7 至 +3.0） |
| Antigravity 2 | Strip commas in canon to fix Muqatta'at | +0.6 | 看不出：+0.0（-9.1 至 +9.1） | +0.0（+0.0 至 +0.0） |
| Antigravity 2 | Increase MAX_GAP_J to 500 | +0.0 | 看不出：+0.0（-9.1 至 +9.1） | +0.0（+0.0 至 +0.0） |
| Claude Code 1 | trigram detection + SW alignment split | +87.5 | 真有用：+87.2（+36.5 至 +99.1） | +91.8（+86.9 至 +96.8） |
| Claude Code 1 | exclude 999xxx non-Quran supplications from detection | +2.6 | 看不出：+0.9（-8.2 至 +10.6） | +0.9（-0.9 至 +2.8） |
| Claude Code 1 | collapse 9/12-digit sub-ayah ids to 6-digit parent | +2.0 | 看不出：+1.5（-6.5 至 +9.9） | +1.5（-0.6 至 +3.6） |
| Claude Code 1 | n-gram backoff (tri->bi->uni) for short transcripts | +0.7 | 看不出：-0.9（-10.6 至 +8.2） | -0.9（-2.8 至 +0.9） |
| Claude Code 1 | deterministic candidate tie-breaks (sid) — fix hashseed variance | +1.3 | 看不出：+0.9（-8.2 至 +10.6） | +0.9（-0.9 至 +2.8） |
| Claude Code 1 | semi-global alignment + strip isti'adha/basmala prefixes | +0.6 | 看不出：+0.6（-7.2 至 +8.3） | +0.6（-0.6 至 +1.7） |
| Claude Code 1 | forbid substitutions in alignment (MISMATCH=-3) | +0.3 | 看不出：-0.7（-8.5 至 +7.0） | -0.7（-1.9 至 +0.4） |
| Claude Code 1 | nearest-neighbour fill for unmatched words | +0.1 | 看不出：+0.0（-7.6 至 +7.6） | +0.0（-0.0 至 +0.0） |
| Claude Code 1 | re-align long unmatched runs (combo recitations) | +0.5 | 看不出：+0.0（-9.1 至 +9.1） | +0.0（+0.0 至 +0.0） |
| Claude Code 1 | handle spelled-out muqattaat openings | +1.2 | 看不出：+0.0（-9.1 至 +9.1） | +0.0（+0.0 至 +0.0） |
| Claude Code 1 | fill tie-break toward next ayah | +0.1 | 看不出：+0.1（-7.5 至 +7.7） | +0.1（-0.0 至 +0.3） |
| Claude Code 2 | greedy anchor+align engine with preamble strip | +37.1 | 真有用：+40.0（+2.6 至 +69.6） | +40.0（+32.4 至 +47.6） |
| Claude Code 2 | surah-sequence semi-global alignment with anchoring | +52.3 | 真有用：+45.7（+5.7 至 +72.8） | +49.1（+41.0 至 +57.2） |
| Claude Code 2 | collapse phrase-split ids to 6-digit parent; exclude pseudo-surahs; deterministic anchor | +4.0 | 看不出：+1.5（-5.9 至 +9.3） | +1.5（-0.6 至 +3.6） |
| Claude Code 2 | insertion-tolerant anchor ranking (multiset overlap) | +0.7 | 看不出：+0.0（-8.3 至 +8.3） | +0.0（+0.0 至 +0.0） |
| Claude Code 2 | bias inserted words to following ayah at boundaries | +0.1 | 看不出：+0.0（-7.0 至 +7.0） | +0.0（-0.0 至 +0.1） |
| Claude Code 2 | center abstain threshold at 0.5 for held-out robustness (train unchanged) | +0.0 | 看不出：+0.0（-8.3 至 +8.3） | +0.0（+0.0 至 +0.0） |
| Claude Code 3 | detection via trigram+SequenceMatcher, split by alignment | +71.7 | 真有用：+71.0（+25.5 至 +90.8） | +73.6（+66.9 至 +80.3） |
| Claude Code 3 | exclude non-quran 999 dua entries from matching | +2.3 | 看不出：+0.0（-8.5 至 +8.5） | +0.0（+0.0 至 +0.0） |
| Claude Code 3 | strip preambles, contiguous-range extraction, fix harakat regex | +13.6 | 真有用：+11.5（+0.3 至 +23.2） | +11.5（+5.4 至 +17.5） |
| Claude Code 3 | deterministic candidate ordering | +1.3 | 看不出：+1.9（-6.8 至 +11.4） | +1.9（-0.7 至 +4.4） |
| Claude Code 3 | collapse sub-ayah ids, extend range to boundary ayahs, bigram fallback | +5.5 | 看不出：+4.7（-3.5 至 +13.2） | +4.7（+1.5 至 +7.8） |
| Claude Code 3 | guarded muqattaat handler for spelled-out openings | +1.2 | 看不出：+0.0（-8.5 至 +8.5） | +0.0（+0.0 至 +0.0） |
| Claude Code 3 | nearest-anchor split assignment for boundary words | +0.1 | 看不出：+0.1（-7.0 至 +7.3） | +0.1（-0.0 至 +0.3） |
| Codex 1 | final state (committed by collector; agent sandbox blocked git writes) | +98.6 | 真有用：+90.7（+51.9 至 +99.2） | +93.9（+89.7 至 +98.1） |
| Codex 2 | exact token surah alignment | +79.0 | 真有用：+76.0（+31.1 至 +92.7） | +77.6（+71.0 至 +84.2） |
| Codex 2 | use compact local alignment | +14.4 | 真有用：+17.8（+0.3 至 +33.8） | +16.9（+11.6 至 +22.1） |
| Codex 2 | normalize muqattaat and exact ayahs | +1.3 | 看不出：+0.0（-8.1 至 +8.1） | +0.0（+0.0 至 +0.0） |
| Codex 2 | add short span fallback | +1.9 | 看不出：-1.6（-9.4 至 +5.6） | -1.6（-3.9 至 +0.6） |
| Codex 2 | trim muqattaat split punctuation | +0.1 | 看不出：+0.0（-8.1 至 +8.1） | +0.0（+0.0 至 +0.0） |
| Codex 3 | fuzzy quran reference alignment | +84.2 | 真有用：+82.7（+32.6 至 +97.1） | +83.8（+77.6 至 +90.0） |
| Codex 3 | trim weak alignment edges | +0.3 | 看不出：-0.7（-12.6 至 +11.6） | -0.7（-6.9 至 +5.6） |
| Codex 3 | only trim edgeless labels | +0.0 | 看不出：+0.6（-7.5 至 +8.7） | +0.6（-1.2 至 +2.4） |
| Codex 3 | restrict letter-name reference expansion | +9.2 | 看不出：+9.6（-0.6 至 +19.9） | +9.6（+5.0 至 +14.2） |
| Codex 3 | tighten short transcript matching | +1.2 | 看不出：+0.0（-9.3 至 +9.3） | +0.0（+0.0 至 +0.0） |
| Codex 3 | iterate weak edge trimming | +1.2 | 看不出：+1.0（-7.0 至 +8.9） | +1.0（-0.4 至 +2.4） |
| Codex 3 | add bounded fuzzy word matching | +0.7 | 看不出：+0.0（-9.3 至 +9.3） | +0.0（+0.0 至 +0.0） |
| Codex 3 | repair unsupported suffix matches | +0.5 | 看不出：+0.0（-9.3 至 +9.3） | +0.0（+0.0 至 +0.0） |
| Codex 3 | limit fuzzy seeds to unknown words | +0.0 | 看不出：+0.0（-9.3 至 +9.3） | +0.0（+0.0 至 +0.0） |
| Codex 3 | merge weak bridge labels | +0.4 | 看不出：+0.0（-9.3 至 +9.3） | +0.0（+0.0 至 +0.0） |
| Codex 3 | strip compact letter punctuation | +0.1 | 看不出：+0.0（-9.3 至 +9.3） | +0.0（+0.0 至 +0.0） |
| Codex 3 | add short ayah fuzzy fallback | +0.7 | 看不出：+0.0（-9.3 至 +9.3） | +0.0（+0.0 至 +0.0） |
| Codex 3 | repair complete previous ayah prefixes | +0.3 | 看不出：+0.0（-9.3 至 +9.3） | +0.0（+0.0 至 +0.0） |
| Cursor 1 | v1: ngram surah detect + semi-global DP align + preamble strip | +75.3 | 真有用：+84.2（+38.4 至 +97.4） | +80.2（+73.3 至 +87.2） |
| Cursor 1 | v2: sliding ayah window before DP align | +3.9 | 看不出：+2.8（-5.1 至 +10.8） | +2.8（-0.7 至 +6.3） |
| Cursor 1 | v3: nearest-neighbor gap fill after DP align | +0.1 | 看不出：+0.1（-6.5 至 +6.7） | +0.1（-0.0 至 +0.3） |
| Cursor 1 | v4: disambiguate close surah candidates via align score | +0.7 | 看不出：+0.0（-7.8 至 +7.8） | +0.0（+0.0 至 +0.0） |
| Cursor 2 | v1: ngram surah detect + semi-global DP + preamble strip | +77.9 | 真有用：+84.2（+35.7 至 +97.6） | +80.2（+73.3 至 +87.2） |
| Cursor 2 | v2: sliding ayah window before DP align | +1.3 | 看不出：+2.8（-5.8 至 +11.4） | +2.8（-0.7 至 +6.3） |
| Cursor 2 | v3: nearest-neighbor gap fill after DP align | +0.1 | 看不出：+0.1（-7.2 至 +7.4） | +0.1（-0.0 至 +0.3） |
| Cursor 2 | v4: disambiguate close surah candidates via align score | +0.7 | 看不出：+0.0（-8.7 至 +8.7） | +0.0（+0.0 至 +0.0） |
| Cursor 2 | v5: fill gap ties toward next ayah | +0.0 | 看不出：+0.0（-7.3 至 +7.3） | +0.0（-0.0 至 +0.0） |
| Cursor 2 | v6: lower surah-hit abstain threshold for short transcripts | +0.7 | 看不出：+0.9（-7.8 至 +10.2） | +0.9（-0.9 至 +2.8） |
| Cursor 2 | v7: add 4-gram anchors to surah detection | +3.3 | 看不出：+2.8（-6.1 至 +13.0） | +2.8（-0.3 至 +5.9） |
| Cursor 2 | v8: add 5-gram anchors to surah detection | +0.7 | 看不出：+0.0（-8.7 至 +8.7） | +0.0（+0.0 至 +0.0） |
| Cursor 3 | v1: ngram surah detect + semi-global DP + preamble strip | +77.9 | 真有用：+84.2（+36.8 至 +97.6） | +80.2（+73.3 至 +87.2） |
| Cursor 3 | v2: sliding ayah window before DP align | +1.3 | 看不出：+2.8（-5.5 至 +11.1） | +2.8（-0.7 至 +6.3） |
| Cursor 3 | v3: nearest-neighbor gap fill after DP align | +0.1 | 看不出：+0.1（-6.9 至 +7.1） | +0.1（-0.0 至 +0.3） |
| Cursor 3 | v4: disambiguate close surah candidates via align score | +0.7 | 看不出：+0.0（-8.3 至 +8.3） | +0.0（+0.0 至 +0.0） |
| Cursor 3 | v5: fill gap ties toward next ayah | -0.6 | 看不出：+0.0（-7.0 至 +7.0） | +0.0（-0.0 至 +0.0） |
| Cursor 3 | v5: 4-5gram surah anchors + lower abstain threshold | +2.6 | 看不出：+0.9（-7.4 至 +9.8） | +0.9（-0.9 至 +2.8） |

## 结论

- **几乎全部提升来自 15 个提交，全在每串的前三步。** 它们平均每个涨了约 63 个百分点，起点只有 1.9 分。其余 65 步里，64 步分不清有没有用。
- **1 个提交确实让成绩变差了**：Antigravity 1 的“Sparse Local DP”。它在开发题上就掉了 15 个百分点，仍然留在了历史里。
- **看不出的 64 个，多半是题太少，不是没用。** 开发题上平均涨 1.4 个百分点，留出题上还有 1.0。我们自己的对照不同，从 2.3 掉到 0.7。

## 没有赢的地方

- **这里没有验证标签准不准。** 贴标签和算平均用的是同一批留出题，挑出来的 15 个自然偏高，不能拿来说明标签没有水分。标签准不准，看我们自己的对照：那里另有一批[核对题](AGENT_LOOPS.md)。
- **题太少，中等的改进认不出来。** 只有 107 道留出题，得分又带小数，一串里最多 13 个提交平分 5% 的错误率。Antigravity 1 的“SequenceMatcher”和“Remove MAX_GAP”涨了 10.0 和 8.3 个百分点，普通的 95% 区间整个大于 0，这里仍然标“看不出”。
- **换成更灵敏的检验也没有帮助。** 第一次用随时可看的检验跑（提交 `cf76303`），之后换成现在的检验，按存下来的逐题得分重算，80 个标签一个也没变。

## 说明

- 这不是排名。每种智能体只有 3 串提交，起点几乎是 0 分，比不出谁更强。
- 任务和数据是论文自带的，不是我们挑的。
