# 已发布软件包的健康检查

维护者从受保护 master 获取当前工具锁，仅读取本源 catalog 分支根文件。完整的官方查询、版本选择、附件匹配及规则差异由主仓发布的独立工具完成。检查、修复、发现和发布分别启停。

## 交接样本

主仓 internal/catalog/testdata/maintenance.json 的 LF 字节 SHA-256 为 079070e04fc6e2c05b87a2ae1793faaa736a7ceef88c009bfa4382f0b0a2aede。Editor v2.1 有两个旧命中，排除 debug 后一个。v2.0、v1.9、v1.8 和 portable 例外仍各命中原有目标。缺少 portable、同产品多候选、目标平台变化均不能写入。主仓测试 TestHealthRepair、TestRepairConstraints，发行工具离线 check.json 样本完整检查 1 包、0 次请求。仅接受 packages 下原有定义文件一份，拒绝改工作流、来源和工具锁。

## 传输故障诊断

从 CLI 0.4.5 起，临时传输故障会在 Actions 日志留下 `registry GET` 记录。`stage` 和 `cause` 标明失败阶段和原因，`status=0` 表示未收到 HTTP 状态，`elapsed_ms` 是本次请求的耗时。`attempt=1` 后可能恢复，最终结果以核验摘要和健康报告为准。

同一只读 GET 最多再试一次，重试计入 `requests`，共用原有时间、请求预算和冷却限制。HTTP 错误、证书验证失败或调用方取消不触发重试。不要因单次传输故障更换令牌或切到匿名额度。

## 运行次序

1. 在 master 手动运行 Check published packages。留空检查到期批次，或输入用逗号分隔的已发布 ID，例如 `github:219616873,github:2325298`。不能输入上游 URL。单批最多 150 包，总计 500 次 REST、15 分钟。CLI 保留上限 470 次、13 分钟。工作流使用只读 GITHUB_TOKEN 核验固定源仓的身份、catalog 分支引用和指定提交的 catalog.json，随后检查上游。两阶段共用请求预算和冷却，认证失败时不切换到匿名请求。
2. 下载同一运行的 health-state、health-report 和 health-markdown。核对提交、修订及清单字节摘要，确认 checker_version 与工具锁一致。分开记录 healthy、abnormal、unknown、deferred、not_due、outside。浏览包 no_release 可以正常。未知或缺页不作为故障确认。报告中的 Unix 时间用 UTC 解释，0 表示没有对应记录。
3. `HEALTH_ACTIVE=true` 开启每日 UTC 09:17 小源轮检。超过 100 包再设 `HEALTH_LARGE=true`，补充其余每三小时的第 17 分。发布轮转优先。检查在发布运行中停止，稍后发起新运行。定时被跳过、延迟或停用时核对实际事件与最后成功时间，不重跑旧尝试，不为保活制造提交。
4. 检查进度仅从同源受信工作流成功运行恢复。旧工具、损坏、过期或不匹配时有限重建，保留可信冷却。发布轮转只读提供当前快照的完整官方观测，同一观测不能重复计数。产物保留 14 天，报告每份最多 1 MiB，状态最多 5 MiB。截短报告不能驱动修复。

<a id="schedule"></a>
## 定时检查排查

先确认默认分支为 master，工作流处于 active，Actions 事件策略允许 schedule。两份工作流的运行标题包含触发表达式或手动事件名及序号。时间以 UTC 为准。按工作流分别查询，避免把正常发布或手动检查算作定时验收。

```sh
gh run list --workflow discover.yml --event schedule --branch master --limit 10
gh run list --workflow health-check.yml --event schedule --branch master --limit 10
```

在线检查成功时，确认工具日志包含 `verified published catalog authenticated=true requests=4`。核验失败时根据 `authenticated`、`requests`、`remaining` 和 `cooldown_until` 区分请求预算、配额预留和冷却。旧版日志仅有预算错误时无法还原具体余额。

没有记录时先核对 cron 合入时间和下一时段。GitHub [可能延迟或丢弃定时事件](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule)。运行创建时间并非计划时间，创建到作业开始才是运行队列等待。已跳过时核对开关、仓库、分支、尝试次数和时段。运行失败先查日志、限流及同期发布，再决定是否另发手动只读检查。手动结果不能证明定时触发。

### 单次只读验收

日常开关仍用 `true` 和 `false`。仅在日常调度关闭、获授权进行一次只读验收时，将相应的 `DISCOVERY_ACTIVE` 或 `HEALTH_ACTIVE` 临时设为 `完整 master SHA/下一运行序号`。以下命令仅读取目标值，在源仓目录执行。

```sh
gh api 'repos/{owner}/{repo}/commits/master' --jq .sha
gh run list --workflow discover.yml --limit 1 --json number --jq '.[0].number + 1'
gh run list --workflow health-check.yml --limit 1 --json number --jq '.[0].number + 1'
```

序号按工作流分别计算，包含手动和跳过的运行，不是运行 ID。发现仍用 UTC 00:17，必须保持 DISCOVERY_MODEL 和 DISCOVERY_WRITE 关闭。单次健康验收接受下一次已有的三小时定时事件，无须打开 HEALTH_LARGE。任一工作流的提交变更、序号被占用或重跑都不会放行后续定时检查。首次运行失败或被跳过也不自动顺延。该值限制运行次数，没有按时间到期的含义。窗口结束务必改回 `false` 并回读，特别是没有事件到达时。不得为等候延迟事件频繁改 cron 或依赖本机轮询停写。

验收取受保护 master 的首轮 schedule 和相应状态、报告，核对工具锁、目录修订、上一轮状态及用量。发现应另核对模型和投稿均跳过、PR 与引用未变。健康检查按包对比到期状态，未到期不代表故障消失。

## 仓库改名与转移

仓库变量 `TRANSFER_WRITE=true` 启用 [Propose repository transfers](../.github/workflows/transfer.yml)。仅跟随 master 首次成功的定时健康检查。手动轮检不投稿。健康检查本身保持只读，迁移任务只在有候选时使用现有 discovery-submission 环境中的投稿 App，与发现及规则修复共用队列、每日和未合并名额。关闭该变量暂停新提单，已有 PR 仍需人工处理。

1. 只考虑报告中 `unknown / moved` 且带有规范新路径的项目。核对检查器、master、目录提交、修订、清单摘要和原定义。分别按旧路径、新路径和数字 ID 向 GitHub 查询，三者必须指向同一个公开仓库。旧地址被复用、仓库变为私有、身份不符或目标文件已存在时不提交。
2. 每轮最多创建一份 `bot/transfer/` 草稿。工作流读取报告需两次 API 请求，迁移任务最多使用 60 次请求，提单前按本轮扫描用量和 30 次控制预算预留量扣减可用额度。发布中、预算不足或基线变化时推迟。重复检查不会重开相同迁移的已关闭 PR。
3. 仅移动原定义，更新 owner、name 和引用原仓库的图标地址。保留软件包 ID、图标文件版本和附件规则。可信 PR 检查从 master 重新生成期望文件、核对完整 Git 差异及仓库身份，再用锁定工具试聚合。请人工复核新仓库、图标和实际附件后将草稿转为待审并手动合并。此流程不使用 Issue 自动合并或附件规则修复开关。

## 规则复核与授权

- 手动运行 Review package repairs。普通入口仅出建议。没有最近成功目标、两次独立到期确认、完整三版历史以及必要的分界和例外时，维护者自行调查。首次检查、提前重检及首次遇见的失效规则都不直接修复。健康检查只读，不创建 Issue 或主动变更目录。
- 检查器只接受可证明的动态目标。限定同一 profile 的 rules 和 release_rules。复核候选、申请令牌前和可信 PR 检查均独立调用锁定工具。模板、定义、修订、master 或上游事实变化时等待新一轮检查。规则修复不依赖模型。
- 投稿默认关闭。单独审批后才可通过维护 PR 修改 repair-policy.json。受限测试设置 dry_run 为 false，test_ids 最多两个数字字符串。每次只选其中一个 REPAIR_TEST_ID。受保护的 repair-submission 环境仅限 master，配置 REPAIR_APP_ID 与 REPAIR_PRIVATE_KEY。必须与 DISCOVERY_BOT_ID 对应同一被审核 App，只授予本仓内容和 PR 读写，不能改工作流或状态。共享 App 的人工审核豁免仅限[收录申请](discovery.md#issue-自动投稿)使用，修复流程不得自动合并。复查保护和凭据后临时开启 REPAIR_WRITE，维护者手动触发。调度复核另由 REPAIR_ACTIVE 开关控制，UTC 09:37。定时写入还要求受审的空测试名单和单独授权。
- 自动发现和修复每个 UTC 日合计最多 3 条 PR。用户推荐每天另有 20 条。三者共用 registry-submissions，同时最多打开 10 条机器人 PR。遇关闭的修复单，按实际作者、单文件路径、提交末行指纹和真实 PR 复原决定。相同故障不再投稿，变更后重评。推送断线先核查远程与 PR，仅可补建完全相同且从未提交过的孤立分支。保留冲突分支，交人工处置。

## 停用与恢复

立即关闭 REPAIR_WRITE，核对未结束作业、bot/repair 分支及 PR，再按范围关闭 REPAIR_ACTIVE、暂停 App 并移除环境密钥。共享 App 另有使用者时先确认影响。通过维护 PR 恢复 dry_run、清空名单，删除临时 ID。关闭 HEALTH_ACTIVE 不改变 CATALOG_ACTIVE。重新启用先做只读对账。工具退锁见[维护说明](README.md)，旧工具没有 check、repair 时先关闭依赖它们的工作流。错误规则通过新的人工修订更正，不能回退发布引用。
