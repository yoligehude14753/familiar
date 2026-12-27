# 记忆检索：召回与名次（10L recall fix）

> **10L 历史评测（2026-12-13）；旧基线结论不代表现状**：下文保留当时的 P@5 / MRR 与延迟数据作证据；文中“未重建库仍坏 / memory_items 不可达”等是旧基线判断，现行单口径 `memory_fts`（trigram + bigram）与边界以 [DECISIONS_AND_BOUNDARIES.md](DECISIONS_AND_BOUNDARIES.md)、[memory.md](memory.md) 和 [ARCHITECTURE_FEATURE_LEDGER.md](../../ARCHITECTURE_FEATURE_LEDGER.md) 为准。

一句话：**索引口径修好只是让「能查到」；名次还得自己算**。这一轮只动检索侧（排序 + 索引口径），
不碰记忆的写入、整理、遗忘语义。

## 症状（对快照副本实测，8 条真实模糊查询）

1. 快照库 `memory_fts.kind` 是旧版 `rebuild_index` 写进去的**语义 kind**（fact / state / event…），
   而 `search` 判的是**角色** `'claim'` → BM25 档、LIKE 档在既有数据上整批落空（`MEMORY.md` 分块也一样：
   旧库里有 5,451 行 claims，索引里一行 `claim` 都没有）。按当前 `rebuild_index` 重建后这一档才回来。
2. 名次由「档位 → 命中词个数 → 入库 rowid」决定：中文滑窗把「成都的行程」切成 2 字 / 3 字两套互相重叠的词，
   数命中个数会让「的行」「那个」这类残片和「成都」一样值钱；LIKE 档候选按 `rowid DESC` 取，
   名次实际上跟着入库顺序走，「上周」「那个酒店」「上次那个单」全都不对。
3. 没有时间窗参数：`created_at` / `valid_until` 在检索里没被用；`quote`（他的原话）不参与检索；
   `claims.topic` 有值（10,245 条）却没有入口——正文里没有那个词就查不到。

## 改了什么（`core/src/pam/mem/memory.py`）

四档候选（BM25 1.0 / LIKE 0.9 / 观察条目 0.6 / 旧说法 0.3）算同一个分再排：

```
score = 档位权重 × 覆盖 × salience 权重 × 时间衰减 × topic 加权
覆盖   = 0.5 × 字符覆盖（中文按字、英文按词）+ 0.5 × 检索词覆盖（候选池内 IDF 加权）
salience 权重 = {1: 0.8, 2: 1.0, 3: 1.2}
时间衰减 = 0.5^(天数 / 30)，天数按整天向下取整
topic 加权 = 命中词也出现在 claims.topic 里 → ×(1 + 0.6)
```

- **topic 是独立入口**（`_topic_candidates`）：「那个酒店」正文里没有「全季」，但 `claims.topic` 里写着
  「酒店预订」「天津住宿预订」，靠这一路进来并按 `TOPIC_BOOST` 加权。只扫 claim 的 topic 一列、两字以上的词才查。
- **名次不再由入库顺序决定**：LIKE 档的 `rowid DESC` 只用来定**候选窗口**（最近写进索引的先进池），
  名次由分数决定；`_scored_supplements` 让补充档（观察条目 / 旧说法）也按同一个分排，不再按命中词数。
- **时间衰减只压带时效的东西**（`_row_decay`）：`pending` / `retry` / `stuck`（刚记下、待整理）、观察条目、
  日记按时间变淡；`kept` / `demoted`（并进常用页的长期事实）不衰减——「房租 5800、房东周敏」两年后还是这样，
  衰减它只会让新写进 `MEMORY.md` 的那一行反过来把它压下去（`test_memory_layers` 守着这条）。
- **时间窗**（`since` / `until`，epoch 秒或 `YYYY-MM-DD`）：落在窗口外的候选不参与；没有日期的
  `MEMORY.md` / 人物页分块在有窗口时不算进来。查询里带「上周 / 昨天 / 前天 / 本周 / 上个月 / 最近三天 /
  三天前」时 `parse_time_window` 自动折成窗口（只认能落到日历上的说法，认不出来不猜）。
- **只有时间没有内容词的查询**（「上周」）：`_window_only` 按窗口列条目与观察条目，不再返回空。

## 实测（heyi，快照副本 158MB / 53,579 items / 10,441 claims / FTS 5,451 行）

金标准不过检索代码：脚本直接对库按 SQL / 日历算（`core/scripts/eval_recall_fix.py` 的 `gold_specs`）。
P@5 = 前 5 条命中金标准条数 / 5；MRR = 首条命中的排名倒数。

| 阶段 | P@5 | MRR | 有命中的查询 | P50 | P95 |
| --- | --- | --- | --- | --- | --- |
| 旧排序 / 未重建（今天线上口径） | 0.05 | 0.12 | 1/8 | 1.8ms | 48.5ms |
| 新排序 / 未重建 | 0.30 | 0.42 | 4/8 | 6.2ms | 57.3ms |
| 旧排序 / 重建后 | 0.25 | 0.62 | 5/8 | 1.9ms | 50.0ms |
| 新排序 / 重建后 | 0.45 | 0.90 | 8/8 | 6.1ms | 56.8ms |

逐条（新排序 / 重建后，`hits@5 / 首条命中排名`）：成都的行程 1/5、复诊 1/1、球票 1/1、那个酒店 5/1、
上次那个单 2/1、房东 2/1、咖啡 1/1、上周 5/1。「那个酒店」的窄口径（正文含「全季酒店」那一条）落在第 2 位。

延迟：P50 1.9 → 6.1ms，P95 50 → 56.8ms。新增的是 topic 入口这一遍（单列 LIKE，P50 2.3ms / P95 5.7ms）
和池内重排（几百条，微秒级）；P95 的大头仍是**既有**的观察条目档全表 LIKE（`retrieval.item_scan`，
「成都的行程」「上次那个单」40–57ms），不在这一轮的账上。

## 已知边界（别当成已修）

- **语义缺口没修**：「上次那个单」的正文写的是「订单」，查询里的「单」是一字词（`query_terms` 丢单字），
  词面对不上；这一条靠词表 / 向量才有救，靠排序参数修不动。
- **未重建的库仍然是坏的**：`kind` 口径不修，BM25 / LIKE 两档全空（新排序能到 0.30 全靠观察条目档和
  topic / 时间窗，但分块与既有 claims 仍然进不来）。重建在 `reindex` 里自动发生，升级后第一轮就好。
- **`topic` 只认 claims**：`memory_items` 没有 topic 列；`quote` 没进检索面（要能搜他的原话，
  得先定「搜到原话怎么用」，是另一件事）。
- **观察条目档仍是全表 LIKE**：本轮的分数只让它的入选更准，没让它更快。

## 复跑

```bash
# 副本，不动 local_snapshot 原件
cp ~/work/familiar-eval/eval/world/local_snapshot/world_base.db /tmp/wb.db
cd core && uv run --frozen python scripts/eval_recall_fix.py --db /tmp/wb.db --phase baseline --repeat 10
cd core && uv run --frozen python scripts/eval_recall_fix.py --db /tmp/wb.db --phase rebuilt --rebuild --repeat 10
cd core && uv run --frozen pytest tests/test_10l_recall_ranking.py tests/test_memory_search_surface.py -q
```

单测里守着这一轮的每一条：`tests/test_10l_recall_ranking.py`（topic 入口 / 衰减压过入库顺序 /
salience / since-until / 「上周」折窗口 / 长期事实不衰减）。
