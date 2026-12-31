# 目录交换约定

## 可选扩展

基础清单和工具锁固定使用 `schema_version=1`、`match_version=1`。老客户端严格检查基础字段，因此不得向 `catalog.json` 的 `display` 或旧图标包追加统计字段。新能力按扩展分别声明版本。客户端忽略无法识别的扩展和可选字段，扩展缺失或校验失败不影响基础清单和下载规则。

- `catalog-index.json` 和 `stats.json` 随同一提交发布，各自最多 1 MiB。两者均包含整数 `version`（当前为 1）、`catalog_id` 和 `snapshot_hash`，其中摘要为同一提交 `catalog.json` 原始字节的小写 SHA-256。索引的 `extensions.stats` 包含 `version`、`size`（统计文件字节数）和 `sha256`。文件名固定，客户端不跟随任意外部地址。
- 版本 1 还可在 `extensions` 下提供 `icons_index`、`icons`、`listings`，分别对应 `icons-index.json`、`icons.json` 和 `listings.json`。每项使用 `version: 1`、`size` 和 `sha256` 描述原始文件。完整图标不超过 1 MiB 时省略 `icons_index`。
- 独立分支 `catalog-head` 只包含 `catalog-head.json`。外层按顺序为 `signed` 和 `signature`。签名输入为 `signed` 的紧凑 UTF-8 JSON，无空格、换行或 BOM，依次包含 `version`（1）、`repository_id`、`owner_id`、`catalog_id`、`branch`（catalog）、`commit`、`sequence`、`index_sha256`、`published_at`、`expires_at`、`key_id`（gittrove-catalog-v1）。时间为 Unix 整秒，序号从 1 开始，每次发布或续签递增，独立于清单 revision。Ed25519 签名使用标准带填充 Base64。索引摘要为同一提交的原始字节 SHA-256 小写十六进制。该分支不改变旧客户端读取的 catalog 树。
- 空文件 `catalog-index.sha256-<hex>` 的名称后缀为同一提交的 `catalog-index.json` 原始字节的小写 SHA-256。客户端从核验过仓库身份、分支和提交的官方目录读取该名称。缺少标记时仅直接读取官方根索引。旧客户端可以忽略新增字段和目录项。
- `stats.json` 的 `apps` 数组按 `package_id` 关联清单，每项须有匹配的 `repository` 和最近观察的 `checked_at`。可选字段 `stars` 为非负整数，`language` 为字符串，`topics` 为最多 20 项的非空字符串数组，与软件源标签分开。字段缺失表示未知，0、空语言和空数组是有效观察。
- 采集时间按字段比较。某字段沿用更早的结果时，使用 `stars_at`、`language_at` 或 `topics_at` 保留真实采集时间，省略时使用 `checked_at`。时间均为 UTC RFC3339 整秒并以 Z 结尾。仓库 ID、所有者或名称不匹配时，不复用原记录。
- 统计数据不会改变发行时间、附件选择和下载校验。仅统计发生变化时，发布提交可以前进，基础清单字节和修订号保持不变。

## v1 交换约定

两仓以主仓库 internal/catalog/testdata 的 source/、minimal.json、catalog.json、facts.json 和反例 invalid.json 为共同验收输入。维护者只需样本和已核验的独立工具。以下约定适用于 schema_version 和 match_version 均为 1 的组合。v0.4.1 可读 D1 预览样本，最低版本可省略或填 0.4.0、0.4.1。未知组合、未知字段、缺必填、null、重复键、非 UTF-8、尾随文档整份拒绝。

| 文件 | 必填 | 可以省略 |
| --- | --- | --- |
| catalog.source.json | schema_version、match_version、catalog_id（小写随机 UUID）、name | min_client_version、description、publisher、categories（id、name） |
| 单包 | id 为 github: 加 repository.id，repository 含 id、owner、name，name，release | description、tags、category_id、profiles、icon_url |
| catalog.json | 源头字段加 revision（1～2147483647）、updated_at、packages 和 display 两个等长数组，按 package_id 关联 | 同源头。0 包时两个数组都写 [] |
| facts.json | catalog_id、observations。每项含 package_id、repository、policy（同 release 策略）、observed_at、status、complete、assets | ready 必带 release，其余无 release。资产含 asset_id、name、size，可带官方 sha256。只记已核对的完整上传项，未完成时不可得出唯一命中 |

所有时间用 UTC RFC3339 Z。数字身份用无前导零的十进制字符串，范围为正 int64。字节数为非负 int64。可选文字和列表缺省表示无，布尔条件缺省为假。分类和包 ID 在源内唯一，模板 ID 在包内唯一，组 ID 在模板内唯一，rule_id 在组内唯一。分类引用必须存在。禁止投稿携带生成字段、expected、下载地址、路径或授权。

- latest 必填 channel 取 stable 或 include_prerelease。pinned 必填 release_id、原始 tag，可带非空 locked_assets，字段同事实资产，摘要只代表作者预期。
- 模板必须有 id、name、os（windows/darwin/linux/android/ios/other/any）、arch（amd64/386/arm64/arm/riscv64/universal/other/any），可带 product、build、rules、release_rules。组含 id、selector、rules。精确 tag 优先于三段正式版本区间 [min_inclusive,max_exclusive)，再取显式 rules（保留 ID default）。禁止重叠区间。
- 规则必填 rule_id、enabled 和 match_policy（all/unique）。可选 name、extension、other_extensions、os、arch、build、other_os、other_arch、other_build、pattern、include_keywords、any_keyword、exclude_keywords。须有正向条件。仅规则决定匹配。
- display 项含 package_id、observed_at、status 和 profiles。ready 带 release（release_id、tag、prerelease、published_at），其余 no_release 或 unavailable 只带空模板列表。每模板含 profile_id、可选 group_id、status（no_rule/no_match/ambiguous/matched）、有效去重 count 和按文件名、ID 排序的前 3 个 assets（asset_id、name、size、format）。无后缀时 format 为空串。
- 发布按包 ID 排序，模板按定义顺序。紧凑 UTF-8 JSON 末尾单 LF。上限 8 MiB、16 层、1000 包、64 分类，每包 16 标签及 16 模板，每模板 16 个版本组、共 128 条规则，每组 32 条。格式、包含词、排除词各 16 项。标识、名称、关键词、模式 128 字符，简介 1024 字符，发行标签与附件名 1024 字节。达到总预算 80% 预警。

`icon_url` 仅用于源定义，最多 1024 个 ASCII 字符，只接受 [GitHub 仓库图片地址](../icons/README.md)。省略时保留自动采集。发布器只向客户端提供图标数据，`catalog.json` 的 packages 不包含该字段。

桌面端的三类产物和正反例见[互通演练](../examples/README.md)。投稿对象只按目标目录的协议组合校验。
