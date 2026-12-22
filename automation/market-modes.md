# 分类和评分切换矩阵 v1

关闭沿用已审核的兼容路径。报告只在隔离副本计算，不修改游标、写入清单或生产额度。生效只改变已获准的投稿内容或次序。下表假定工具支持相应模式且策略校验通过。

| 分类 | 评分 | 投稿分类 | 选择顺序 | 独立对照 |
| --- | --- | --- | --- | --- |
| 关闭 | 关闭 | 原分类 | 原序 | 无 |
| 关闭 | 报告 | 原分类 | 原序 | 质量 |
| 关闭 | 生效 | 原分类 | 评分排序 | 无 |
| 报告 | 关闭 | 原分类 | 原序 | 分类 |
| 报告 | 报告 | 原分类 | 原序 | 分类和质量 |
| 报告 | 生效 | 原分类 | 按原分类评分排序 | 分类 |
| 生效 | 关闭 | 新分类 | 原序 | 无 |
| 生效 | 报告 | 新分类 | 原序 | 按新分类评估质量 |
| 生效 | 生效 | 新分类 | 按新分类评分排序 | 无 |

- 仅使用支持 `add` 和 `icon_url` 的锁定工具。工具不匹配时停止投稿，切换评分模式不改变工具要求。
- 旧目录可模拟新分类，生效须新字典已发布。旧目录缺少可比用途时平台增量为零。退役分类不能再写入，原模式遇到无法兼容的分类转人工。恢复时只发布更高修订。
- 手动发现永远只读。定时写入还须满足默认分支、正常排程、写入开关、非 dry_run、预算、历史、复验和身份检查。评分生效时缺项或不足 65 分不补位。人工决定优先，未决分类不投稿，收录 PR 须人工审核合并。自动修复、模型与翻译保持关闭。

## 分类对照与审核反馈

在软件源根目录运行 `python -X utf8 automation/market_replay.py` 可检查固定开发样本，不能将其计为真实对照。正式盲审先隐藏分类结果、分数和建议，按数字 ID 记录人工主类。分类为 report 时读取 discovery-comparison 产物中的 comparison.json，分类为 active 时也可读取 discovery-report.json。`decisions[].metadata` 保存公开的仓库名、上游简介和 Topics。report 模式的 `shadow` 仅用于比较，原 `classification` 继续供投稿复验。active 模式直接取 `classification`。关闭时不记录新材料。

高置信度 high 对应 P1，较高置信度 corroborated 对应 P2。medium 的 suggestion 仅供人工审核，low 没有建议。两者的 category 都为空，不能写入投稿。人工覆盖 P0 单独记录。评分函数不使用置信度。

示例 reviews.json（虚构 ID）。可选 phrases 须从上游简介逐字摘录。

```json
{"123":{"category_id":"transfer","phrases":["sync across devices"]}}
```

```powershell
python -X utf8 automation/classification_review.py reviews.json day1/comparison.json day2/comparison.json > feedback.json
```

同一批使用同一策略和时间段的报告，按仓库 ID 选最近一次有效分类。缺少对应记录、主类未知或引用与原文不符时退出报错。records 保留原文、证据、判定、人工类别与策略摘要，candidates 按人工类别统计未用于判定的主题、命中短语和补充摘录。每个词在同一仓库同一组中只计一次。优先检查高频分歧及反例，确认用途、补充测试后再人工维护词典。命令仅输出 JSON，不写策略或修改已审核记录。
