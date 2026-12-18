# 已发布软件包的健康检查

维护者从受保护 master 获取当前工具锁，仅读取本源 catalog 分支根文件。完整的官方查询、版本选择、附件匹配及规则差异由主仓发布的独立工具完成。检查、修复、发现和发布分别启停。

## 交接样本

主仓 internal/catalog/testdata/maintenance.json 的 LF 字节 SHA-256 为 079070e04fc6e2c05b87a2ae1793faaa736a7ceef88c009bfa4382f0b0a2aede。Editor v2.1 有两个旧命中，排除 debug 后一个。v2.0、v1.9、v1.8 和 portable 例外仍各命中原有目标。缺少 portable、同产品多候选、目标平台变化均不能写入。主仓测试 TestHealthRepair、TestRepairConstraints，发行工具离线 check.json 样本完整检查 1 包、0 次请求。仅接受 packages 下原有定义文件一份，拒绝改工作流、来源和工具锁。

## 运行次序

1. 在 master 手动运行 Check published packages。留空检查到期批次，或输入用逗号分隔的已发布 ID，例如 `github:219616873,github:2325298`。不能输入上游 URL。单批最多 150 包，总计 500 次 REST、15 分钟。CLI 保留上限 470 次、13 分钟。匿名目录读取与认证上游均计入本轮请求。
2. 下载同一运行的 health-state、health-report 和 health-markdown。核对提交、修订及清单字节摘要，确认 checker_version 与工具锁一致。分开记录 healthy、abnormal、unknown、deferred、not_due、outside。浏览包 no_release 可以正常。未知或缺页不作为故障确认。报告中的 Unix 时间用 UTC 解释，0 表示没有对应记录。
3. `HEALTH_ACTIVE=true` 开启每日 UTC 09:17 小源轮检。超过 100 包再设 `HEALTH_LARGE=true`，补充其余每三小时的第 17 分。发布轮转优先。检查在发布运行中停止，稍后发起新运行。定时被跳过、延迟或停用时核对实际事件与最后成功时间，不重跑旧尝试，不为保活制造提交。
4. 检查进度仅从同源受信工作流成功运行恢复。旧工具、损坏、过期或不匹配时有限重建，保留可信冷却。发布轮转只读提供当前快照的完整官方观测，同一观测不能重复计数。产物保留 14 天，报告每份最多 1 MiB，状态最多 5 MiB。截短报告不能驱动修复。

## 规则复核与授权

- 手动运行 Review package repairs。普通入口仅出建议。没有最近成功目标、两次独立到期确认、完整三版历史以及必要的分界和例外时，维护者自行调查。首次检查、提前重检及首次遇见的失效规则都不直接修复。健康检查只读，不创建 Issue 或主动变更目录。
- 检查器只接受可证明的动态目标。限定同一 profile 的 rules 和 release_rules。复核候选、申请令牌前和可信 PR 检查均独立调用锁定工具。模板、定义、修订、master 或上游事实变化时等待新一轮检查。规则修复不依赖模型。
- 投稿默认关闭。单独审批后才可通过维护 PR 修改 repair-policy.json。受限测试设置 dry_run 为 false，test_ids 最多两个数字字符串。每次只选其中一个 REPAIR_TEST_ID。受保护的 repair-submission 环境仅限 master，配置 REPAIR_APP_ID 与 REPAIR_PRIVATE_KEY。必须与 DISCOVERY_BOT_ID 对应同一被审核 App，只授予本仓内容和 PR 读写，不能改工作流、状态或绕过分支规则。复查保护和凭据后临时开启 REPAIR_WRITE，维护者手动触发。调度复核另由 REPAIR_ACTIVE 开关控制，UTC 09:37。定时写入还要求受审的空测试名单和单独授权。
- 发现和修复共用 registry-submissions，以及每 UTC 日 3 条、同时 10 条机器人 PR 上限。遇关闭的修复单，按实际作者、单文件路径、提交末行指纹和真实 PR 复原决定。相同故障不再投稿，变更后重评。推送断线先核查远程与 PR，仅可补建完全相同且从未提交过的孤立分支。保留冲突分支，交人工处置。

## 停用与恢复

立即关闭 REPAIR_WRITE，核对未结束作业、bot/repair 分支及 PR，再按范围关闭 REPAIR_ACTIVE、暂停 App 并移除环境密钥。共享 App 另有使用者时先确认影响。通过维护 PR 恢复 dry_run、清空名单，删除临时 ID。关闭 HEALTH_ACTIVE 不改变 CATALOG_ACTIVE。重新启用先做只读对账。工具退锁见[维护说明](README.md)，旧工具没有 check、repair 时先关闭依赖它们的工作流。错误规则通过新的人工修订更正，不能回退发布引用。
