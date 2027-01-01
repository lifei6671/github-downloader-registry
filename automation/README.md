# 工具版本锁

表单申请的权限、配置和重试见[Issue 自动投稿](discovery.md#issue-自动投稿)。

[发现与受限投稿](discovery.md)、[健康检查与修复](health.md)和发布共用这一份锁。发现只生成候选。只有合并后的 master 定义才能进入发布流程。

正式锁为 [tool-version.json](tool-version.json)，字段见 [Schema](../schemas/tool-version.schema.json)。勿在 master 放入测试锁、二进制或候选目录。

维护者独立审核工具升级。仅历史版本 0.4.1 至 0.4.10 使用 `lifei6671/github-downloader` 的 `vX.Y.Z` 正式发行附件。新版本固定使用 `lifei6671/github-downloader-registry` 的 `registry-vX.Y.Z` 正式发行附件。两者均要求标签与版本精确匹配，commit 必须等于主仓库构建提交，附件文件名中的版本和目标平台也要一致。每个平台的 SHA-256 从受信任构建记录独立核对。禁止从投稿目录读取锁、工具路径、脚本或取件地址。

先校验最终文件的字节摘要，再赋予执行权限，运行 version 对照 version、commit、platform、schema_version 和 match_version。任何缺失或不一致立即停止。缓存命中也重验，不能改用 latest、源码编译或未验证的备份。在仓库根目录执行 `python3 -m unittest discover -s automation` 检查维护脚本。投稿表单的分类一致性检查需要 PyYAML。工作流分流测试还需要 Bash 和 jq，缺少依赖时单独跳过。预览、轮转和聚合使用同一把锁。

## 独立发行 Registry CLI

1. 维护者在主仓库审核过的提交上推送 `registry-vX.Y.Z` 标签。核对 [Build Registry CLI](https://github.com/lifei6671/github-downloader/actions/workflows/registry.yml) 的运行编号、完整提交、三平台测试和摘要。手动预览不参与发行。
2. 在本仓库可信的 master 根目录，用已登录的 GitHub CLI 和 Python 运行 `python3 automation/draft_registry.py RUN_ID MAIN_COMMIT`。脚本下载指定运行的 `registry-bundle`，只读取三个文件和 SHA256SUMS，不执行二进制。逐项对照主仓库构建日志，确认本仓库尚无同名标签或草稿。
3. 获得发行授权后，用相同参数追加 `--draft`。脚本仅在本仓库创建草稿，标签指向本仓库 master 提交。核对来源、附件和摘要后再公开。无需将本仓库写令牌交给主仓库。
4. 公开后单独提交工具锁维护 PR。填写本仓库名称、精确标签、主仓库构建提交和独立核对的三平台摘要。草稿和临时制品不得写入正式锁。

## 审核和权限

本仓使用仓库级 Actions 事件策略，允许 `pull_request`、`pull_request_target`、`push`、`workflow_dispatch` 和 `schedule`。启用自动投稿还需在 Settings → Actions → Policies 的事件白名单中允许 `issues`，核对触发者范围覆盖普通申请人。公开仓库的[默认策略](https://docs.github.com/en/actions/reference/security/securely-using-pull_request_target)可能在作业启动前拦截可信检查。请先核对基线代码、权限及未受信任输入的处理，再配置策略。启动失败不能作为投稿已通过或已拒绝的依据。

- master 禁删、禁强推，所有变更经 PR。普通投稿只改一份定义，必须基于最新 master，重新提交须重新审核。必需检查 `registry/validated` 限 GitHub Actions 应用。基线作业只读、检查回报作业只能写状态。普通反馈不提供可信结果。所有 Action 版本固定完整提交。
- 普通及发现投稿的 PR 校验从一次抓取的 catalog 读取展示数据，用锁定的 CLI 对可信 master 离线执行 resolve 和 build。未变的定义沿用已有展示，尚未发布的新增或修改项仅在临时基线中标为 unavailable。再用 `--changes` 核验 PR 相对 master 的变更，要求只变更目标包且无删除。临时基线不会发布。校验期间 catalog 前进不影响这类 PR，master 和 PR head 仍须保持不变。修复投稿的故障证据仍须绑定发布快照，投稿前初审、自动合并和正式发布的基线检查保持不变。
- CODEOWNERS 由维护者审核。单人维护期间，管理员只能在 PR 上豁免人工批准，仍须独立核对差异和验证记录。首批工作流、锁和样本通过引导 PR 合入，随后启用必需检查。[Issue 自动收录](discovery.md#issue-自动投稿)仅允许投稿 App 通过 PR 豁免 Owner review，保留独立校验、最新基线和禁止直推规则。其他投稿仍需人工审核。
- 维护 PR 仅适用于维护者本人在本仓库的 `dev/maintenance-*` 分支。锁升级或回退先用双方工具回读已发布清单、重放相同输入、比较语义差异。先将 PR 转为待审。工作流核对目标仓库和分支、作者及来源仓库的数字 ID，并区分大小写检查分支前缀。仅符合条件的维护 PR 跳过单包路径和内容校验，必需状态 `registry/validated` 置为 `pending`。等待 Trusted package check 回报该状态后再审核。重新打开、推送新提交或从草稿转为待审都会重新等待审核。来自其他作者、分叉仓库或其他分支的 PR 仍需通过完整的单包校验。核验源码、工作流权限和附件哈希后，维护者在 master 手动运行 Approve maintenance，填写 PR 编号、完整 head 和独立审核测试记录。该作业只读 PR 信息并为对应 SHA 回报状态，不能改写分支。后续提交必须重验。
- 启用签名发布前，在受保护的 `catalog` 环境配置独立的 `CATALOG_HEAD_PRIVATE_KEY`（Ed25519 PKCS#8 PEM）。对应的原始公钥以 Base64 同时固定在 `automation/catalog-head.pub` 和客户端 `internal/github/catalog-head.pub`。禁止复用应用更新密钥、提交私钥或向 PR 任务提供签名权限。保护 `catalog-head`，禁止删除、强推和绕过发布流程写入。更换密钥前须先更新客户端的信任配置。
- master 的 `Publish catalog` 在目录发布成功或上游失败后均运行独立的 `sign-head` 作业，只读取受保护的 master、catalog、签名归档、通道状态和上一份签名，不读取触发作业的制品。签名作业失败时发出错误注解，在作业摘要中提示，保留已确认的轮询进度和原签名。可从 master 单独手动运行 `Sign catalog` 重试，不重跑轮询。有效期 7 天，剩余不超过 2 天时续签。提交未变且无需续签时，未启用通道发布才跳过目录拉取。签发时重新核查发布分支、根索引标记和签名历史，使用普通快进推送。首次上线先生成带摘要标记的 catalog，再验证签名分支可读，最后分发带公钥的客户端。
- catalog 禁删、禁强推，要求 GitHub Actions 对目标提交回报 `registry/publication`。catalog 环境只接受 master。只读作业生成清单，写入作业校验同次产物、锁、修订和父提交，在同一提交写入 `catalog.json`、`stats.json`、`icons.json` 及需要的索引和分片。独立身份回报状态后执行普通快进推送。发布作业不运行 Registry CLI，不读 PR 产物。
- 写入前的只读 `compatibility` 作业复用发布清单和父提交检查，用[固定的正式版源码](compatibility.py)分别构建 v0.4.11、v0.5.0、v0.6.0。逐版核对标签提交，执行[兼容性用例](compatibility/market_test.go)，用旧目录刷新到候选目录，检查图标分片，逐一核对已发布的附件列表和对应下载计划，再选取一项真实附件验证预览和下载入队。另运行旧版自带的模拟文件传输及重启历史测试。v0.7.0、v0.7.1 单独核对发布公钥、离线载入、续签与撤销更新，并用临时密钥验证候选索引和签名协议，不向兼容作业提供发布密钥。获取、编译、校验或测试失败，以及用例被跳过，均阻止进入写入作业。新增需长期支持的版本时在 `CLIENTS` 中登记已核对的标签和提交。
- 基础清单、源声明和工具锁固定使用协议 (1, 1)。增加可选展示信息时使用独立扩展文件，保留原有 `catalog.json`、`icons.json` 和分片协议。扩展更新可以单独生成发布提交，无需增加基础清单修订号。
- 支持 `REGISTRY_STATS_DATA` 的 CLI 在轮转时复用公开仓库响应，将本批 Star、主要语言、Topics 和核对时间写入独立临时文件。脚本按软件包和仓库身份合并上次发布的统计。未轮到或请求失败时保留上次观察。工具锁仍为 0.4.15 时只从兼容包提取已知的 Star 和语言，不从软件包标签推测 Topics。从 0.4.16 起，若上次发布的统计尚无任何 Topics 字段，首次轮转会将缺失记录提前排入现有队列。每次最多处理 150 个仓库，继续遵守请求预算、轮询间隔和退避。已确认的空数组也是有效结果，剩余项按检查点继续。
- v1 发布时通过 `REGISTRY_MARKET_DATA` 把本轮采集的 Star、主要语言、检查时间和附件交给 `registry icons`。仅在生成作业中使用临时文件，图标采集不传递 GitHub 令牌。未轮到的应用沿用仓库和版本匹配的资料。仅元数据变化时更新同一修订的发布提交。
- 启用 [icon_url](../icons/README.md) 前需先发布支持该字段的 CLI 并升级工具锁，0.4.7 无法读取带此字段的源定义。校验单包投稿时只复制基线已审核的图标。生成作业将 `REGISTRY_ICON_SOURCE` 设为当前可信检出目录，供 `icons` 读取定义和收录文件。只改图标时沿用原清单及修订号，仅图标包变化时也会发布。缓存图片不符合当前校验时直接丢弃该图片，按本轮规则重新采集。
- 旧发布流程可能已记录轮询成功却没有生成对应的 `apps` 条目。发布时将这些缺失项提前加入本轮，遵守上游轮询限制、失败退避和原有请求预算。已收录元数据的应用仍按正常周期检查。

## 签名归档与首次迁移

- 保护 `catalog-signatures` 和 `relay-state`，禁删、禁强推。归档创建和更新必须通过 GitHub Actions 的 `registry/signature-archive` 检查。签名作业在写入前核对暂存提交的父节点、唯一文件和完整内容。通道采集写入尚未开放，保持 `relay-state` 禁止创建和更新。
- 迁移前用客户端固定的公钥逐份核验 `catalog-head` 历史、最高序号、对应目录和公开文件。将 catalog 环境的 `CATALOG_HEAD_BOOTSTRAP` 临时设为已核验的签名分支完整提交 ID，在 master 运行 Sign catalog。确认 `record.json` 的 confirmed 与当前签名原文一致且没有 pending，随即移除变量。历史不明或曾经丢失归档时停止并恢复原历史。
- 兼容测试通过后设置仓库变量 `RELAY_PUBLISH=true`，运行 Publish catalog。无可信采集时只发布累计撤销，不添加通道。发布后必须持续保留撤销记录。每次先预留序号，再写入签名，匿名核验公开目录及全部图标分片后确认归档。中断时从 master 重试 Sign catalog，不手动改记录或复用序号。仅当签名分支丢失且完整归档已核实，才临时设置 `CATALOG_HEAD_RESTORE` 为归档顶端完整提交 ID，成功后移除。

## 初始化、轮转和恢复

首次初始化须确认 catalog 尚不存在，仓库变量 `INIT_COMMIT` 设为已核验 master 完整 SHA。只在 master 手动运行 Publish catalog 并选择 initialize。核对匿名读取的修订 1、源 UUID 和文件摘要后清除该变量，再设 `CATALOG_ACTIVE=true`。已有发布分支丢失时停止并恢复原历史，不得重新初始化。

合并到 master 后立即检查变更。UTC 12:47 每日轮转，另在 00、03、06、09、15、18、21 时的第 47 分钟检查。100 包以内只在可信检查点已有到期项时使用额外时段补查，避免上次运行延迟导致漏掉整天。缺少状态只在每日时段重建。超过 100 包时按每三小时分批。正常包成功后至少间隔 24 小时。每批最多 150 包。CLI 串行每秒至多一次，保留 20% 配额，限制为 470 个请求和 13 分钟，给恢复和编排预留 30 个请求及两分钟。未变化不提交。观察时间、重试次数和游标不参与内容修订。

从 Registry CLI 0.4.12 起，已有目录的批量新增和修改超出单轮预算时，成功的中间轮次只上传 rotation，日志中的 pending 表示剩余变更包数。此时 stage、attest、publish 都跳过，catalog 分支保持原样。后续定时任务自动接续，也可在 master 新建 Publish catalog 手动运行，保持 initialize 关闭。不要重跑旧任务。只有核验全部完成后才生成发布清单。首次初始化和单包审核仍要求当轮完成。

在同仓 master 的 Publish catalog 最近 12 次已完成运行中，按工作流运行序号从新到旧查找至多五份 rotation，不依赖制品 ID 大小或全仓制品顺序，校验路径、事件、时间、大小、快照及协议。仅成功且快照一致的状态可以恢复进度。失败候选的全局限流截止时间仍生效。超过 14 天、已损坏或已取消的状态不得用于跳过工作。没有可信状态时按同一批量上限重建。

写入前重读 master 与 catalog。master 更新由后续运行重建，发布分支变化时停止本轮，等待新运行重新比较。网络响应丢失时先比对远端 SHA，原基线未变时最多再试一次。失败后检查日志、限流时间与实际远端，再从最新 master 新建一次 Publish catalog 手动运行，保持 initialize 关闭。禁止直接重跑旧任务推进游标。需要撤销内容时用维护 PR 恢复旧定义，发布更高修订，不能回退 catalog 引用。

## 图标续跑

从 Registry CLI 0.4.13 起，生成作业把本轮目录核验完成的检查点作为 `REGISTRY_STATE` 交给 `icons`，验证其 `REGISTRY_NEXT_STATE` 的来源提交、目录摘要和大小后再保存到轮转制品。目录核验未完成时只保存包进度。需要当天续跑时，在 master 上再次触发发布工作流，保持初始化关闭。每次等上一轮成功后再触发，恢复对应快照的进度。

## 首次收录时间

发布时由 [listings.py](listings.py) 根据已校验的清单和父提交生成 `listings.json`，与 `catalog.json` 同一提交发布。文件包含目录 ID、修订、清单原始字节的 SHA-256 和按包 ID 排序的 `entries`。每条记录的 `listed_at` 取首次包含该 `package_id` 的清单 `updated_at`，精确到 UTC 秒。同批收录共用时间。后续发布只增加新 ID，保留下架项目的记录。改名、仓库转移、更新版本和图标不会重置时间。投稿者无需填写日期。

[迁移基线](listings.json) 由 `catalog` 分支修订 1 至 101 回放生成，覆盖 525 个 ID。可在拥有完整发布历史的仓库根目录运行 `python3 automation/listings.py b08b672` 重建。首次迁移核对基线的清单摘要，若发布分支已前进，补读中间修订。之后直接继承父提交的索引。缺失修订、重复 ID、日期无效、摘要不符或文件超过 1 MiB 时停止发布。首次添加索引无需递增清单修订，也不改变 v1 清单格式。

## 商城图标与应用资料分片

完整图标包需要 [Registry CLI 0.4.11](https://github.com/lifei6671/github-downloader-registry/releases/tag/registry-v0.4.11) 或后续兼容版本。升级时先核验正式附件再更新工具锁。0.4.10 会在输出前裁剪数据，回退时应保留含完整分片的发布提交，避免后续轮转丢失图标和附件。

- 与清单同提交生成 `catalog-index.json` 和 `stats.json`，各自不超过 1 MiB。只读作业将统计文件 SHA-256 写入本轮发布清单，写入作业核对实际字节、目录 UUID、基础清单摘要和仓库身份后生成索引。索引为统计、图标索引、兼容图标包和收录日期声明版本、长度和 SHA-256。同一目录只保留当前根索引的空标记文件 `catalog-index.sha256-<hex>`，供客户端通过官方目录核验中转数据，见[扩展协议](../schemas/README.md)。旧客户端仍按原路径读取基础清单和图标。
- 生成作业保存完整 `icons.json`，清单绑定完整包摘要。写入作业复核清单、基线、目录 UUID 和快照摘要。完整包在 1 MiB 以内时只发布单文件。
- 大包按原始字节每 1 MiB 切分，最后一片可不足。版本 1 索引 `icons-index.json` 包含 `version`、`catalog_id`、`snapshot_hash`、`size`、`sha256` 和按序存放各片 SHA-256 的 `parts` 数组。文件名从 `icons-0.part` 连续编号。分片可能位于 UTF-8 字符内部，先拼接再解析。最多 64 片，超限停止发布并保留原提交。
- 旧客户端仍可读取至多 1 MiB 的 `icons.json`，依次保留应用摘要、能放下的图标和完整附件列表。新版和下一轮发布仅在没有索引时使用该文件。索引存在时不接受缺片、错序、错误摘要或跨快照数据。图标单独变化时仍允许目录修订号保持不变。
