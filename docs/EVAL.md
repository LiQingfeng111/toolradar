# ToolRadar 评测说明（不花钱、不调 AI API）

> 目的：让「改算法/改排序有没有变好」变成可复现的数字，而不是感觉。

## 怎么跑

```bash
# 1) 先把评测需要的仓库拉进本地库（GitHub API，公开只读，Token 已在用）
python -m toolradar.cli eval-seed

# 2) 跑评测（不联网）
python -m toolradar.eval
python -m toolradar.eval --json
```

评测集定义在 `toolradar/eval.py`：
- `MATCH_TASKS`：21 条任务描述 → 期望仓库（中英混、跨领域）。评测 agent 匹配（`matcher.match`）。
- `RANK_TASKS`：5 个兴趣主题 → 相关仓库集合。评测 profile 排序（`recommend.recommend_feed(sort="profile")`）。

## 指标

| 指标 | 含义 |
|---|---|
| Top-1 / Top-3 | 期望仓库是否出现在 matcher 返回的第 1 / 前 3 |
| MRR（matcher） | 期望仓库排名的倒数均值（越靠前越高） |
| MRR（ranking） | 第一个相关仓库排名的倒数均值 |
| Precision@10 / NDCG@10 | 前 10 个里相关仓库占比 / 折扣增益 |

`skipped` 表示该任务的目标仓库在本地库里缺失或已归档（语料缺口，不是算法失败）。
ranking 的池子是「所有活跃仓库」，因此 Precision@10 天然低，MRR 更能反映排序位置。

## 当前基线（2026-12-26，语料 73 个仓库）

```
matcher  tasks=21 evaluated=20 skipped=1 top1=0.45 top3=0.75 mrr=0.6488
ranking  tasks=5 mrr=0.1523 precision@10=0.04 ndcg@10=0.1861
```

- matcher 从最初的重叠打分（top1 0.10 / top3 0.10 / mrr 0.10）改到 **BM25 + 概念覆盖**后：top1 0.45、top3 0.75、mrr 0.65。
- ranking 的 MRR 0.15 说明「按你设置的话题排序」目前还不够强（相关仓库多数没进前列）——这是下一步要改的地方。

## 改算法时的规则

1. 先跑一遍，记录三个数字（matcher 的 top1/top3/mrr，ranking 的 mrr）。
2. 只改一个变量，再跑，对比。
3. 数字变好才保留；变差就回滚。
4. 加新的任务到评测集时，**必须先确认目标仓库在库里**（否则会被计为 skipped）。

## 已知局限（诚实说明）

- 评测集只有 21 + 5 条，样本小，只能做回归网，不是权威 benchmark。
- ranking 的「相关」是人工指定的 2~3 个仓库，不是真实点击数据。
- 没有用户点击流，所以无法做线上 A/B；换用 KuaiRand 那样的大数据集需要有独立的数据许可。
- 仓库的 `archived` 状态会把它排除出候选池；评测里已用 skipped 显式暴露这种语料缺口。
