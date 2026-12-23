# 候选发现权限与样本

## Issue 自动投稿

[表单](../.github/ISSUE_TEMPLATE/submit-app.yml)只要求提供一个公开仓库地址。[工作流](../.github/workflows/issue-submission.yml)在主仓库收到以 `[收录]` 开头的 Issue 时处理首次打开和重新打开事件。只有第一栏的 HTTPS 仓库根地址决定采集对象。协议和 `github.com` 域名不区分大小写，保留仓库所有者和仓库名的原始拼写。选填项独立校验，空值忽略，重复、多行或无效的字段不采用。

- 仅对 Issue 自动投稿设置 500 Star 门槛。初审、首次写入前和创建 PR 前通过 GitHub API 核对仓库 ID、完整名称和实时 Star 数。低于门槛或无法确认时保留 Issue，回复申请人并交维护者审核，不自动创建 PR。复用已有分支时仍在创建 PR 前核对。定时发现的 `star_reference` 只影响排序。Star 数不能证明软件安全，维护者仍需核实上游身份、发布流程和附件来源。
- 建议分类匹配源仓库现有分类名称或 ID。保留确定的自动分类和标签，仅在启用分类器且证据不足时用建议补齐主分类。如果名称和简介提供了多个用途类别且分差未达门槛，即使没有强关联 Topic，也按冲突交人工处理。上下文异常同样交人工处理。
- 应用简介可填写最多 120 个字符的单行纯文本，不含链接、用户提及或 Markdown 标记。裸域名、代码围栏、删除线和分隔线也会被过滤。可直接写 Node.js 和 ASP.NET 等技术名称。有效建议用于待审 PR，原文保留在审核说明里。分类器始终使用上游元数据。
- 图标只接受申请项目自身的 GitHub 文件页或原图链接，转换成 `raw.githubusercontent.com` 地址。投稿阶段不请求图片。发布时按[图标规则](../icons/README.md)采集、验证和回退。外站素材由维护者核实后收录到源仓库。
- 申请与实时 Issue 对照，规范化后的建议纳入审核证据。复核时使用同一组建议重新生成定义，检查完整内容和摘要。定时发现和模型流程不接受表单建议。

1. 先将工具锁更新到支持 `add` 和 `icon_url` 的正式 CLI。核验附件后在源仓根目录执行 `registry add --help` 和 `registry validate .`，均通过后再启用。执行 `python3 -m unittest discover -s automation` 和 `actionlint .github/workflows/issue-submission.yml`。
2. 在源仓开启 Issues。在 Settings → Actions → Policies 的事件白名单中允许 `issues`，并确认触发者范围覆盖普通申请人。参见[审核和权限](README.md#审核和权限)。沿用下文的 `discovery-submission` 受保护环境、`DISCOVERY_APP_ID`、`DISCOVERY_PRIVATE_KEY` 和 `DISCOVERY_BOT_ID`，环境只接受 master。配置仓库变量 `ISSUE_SUBMISSIONS=true` 启用，删除或设为 false 停止处理新申请。该开关独立于定时发现和定时写入，无需启用定时投稿。策略的 dry_run 或非空 test_ids 会阻止写入。
3. 只读任务按官方仓库 ID 检查源文件、已发布目录、待审和历史 PR，复用许可、分类、四版附件验证、拒绝和冷却规则以及每日和在审配额。签发 App 令牌前重新校验申请、基线、候选及聚合结果。写入任务只允许创建一个 `bot/discover/<数字 ID>` 分支和单包待审 PR，仍由独立的 `registry/validated` 复核。评论任务只使用工作流自身的 Issues 写权限。
4. 写入任务在创建分支和发起 PR 前分别复核申请。申请内容变化、关闭、上游数据变化或基线移动会阻止继续提交。编辑不会自动重跑。修正问题后先查找同一仓库的 PR 和残留分支，确认无重复后关闭并重新打开申请。内容不确定、额度用完或作业失败时由维护者处理，禁止通过强推覆盖分支。
5. 收录 PR 的正文保留来源说明，并单独写入 `Closes #申请编号`。PR 合并到默认分支 `master` 时，GitHub 自动关闭对应的申请。只关闭 PR 而不合并会保留申请。定时发现生成的 PR 不包含关闭指令。

目录发布、收录申请、定时发现和测试投稿共用 `registry-discovery` 队列。发布期间提交的申请排队等待。初审先比较 master 与已发布目录的定义，忽略单独发布的 `icon_url`。若发布失败或申请先于发布进入队列，定义不一致时立即停止，避免占用队列等待发布。确认 Publish catalog 成功后再重新打开申请。试建仍只允许候选包一项变更，不得删除任何包。许可按 [策略](policy.json) 中的 SPDX 标识精确匹配，包括 `LGPL-3.0` 和 `LGPL-2.1`。

投稿和修复写入任务共用 `registry-submissions` 队列。每组最多保留 100 个等待项，超出后检查被取消的运行。发现任务与收录申请共用 GitHub 请求冷却时间。初审、复验和写入阶段新收到的限流信息单独保存到 `discovery-cooldown`。恢复时按产物名查找，核实来源后取所有可信记录中最晚的截止时间。无产物的运行不会覆盖限流记录，申请也不会推进定时发现的队列或游标。

## 定时发现

本地使用锁定工具，需要时提供只读凭据。默认分支的定时作业和手动试跑是可信入口。日常发现和投稿分别由仓库变量控制。发现、模型、写入和发布互不继承环境。

| 作业 | 允许 | 负例及拒绝位置 |
| --- | --- | --- |
| 发现 | contents、actions、pull-requests 只读。只在主仓产物验锁后运行 | 入口拒绝 fork、非 master 和陌生事件。恢复时拒绝其他工作流、旧尝试和错误仓库 |
| 模型 | 仅受控推理和公开材料 | 无工具、App、发布私钥。解析时拒绝多余字段和指令 |
| 复核 | 基线脚本、版本锁、同次候选及官方事实 | 重算摘要、身份、路径和整树差异。拒绝旧基线、替换附件、外部补丁和越界文件 |
| 投稿 | 专用环境中的受限安装身份，只建 bot/discover 分支和单包 PR | 取得令牌前核验策略、允许名单、历史、权限和名额。禁止强推、改保护分支和批准 |
| PR 门禁 | 受保护基线只读内容和 PR，独立回报仅 statuses 写 | 不运行投稿源码，不使用 PR 的锁，审核绑定最新 head |
| 发布 | 现有 catalog 环境和独立状态回报 | 只接受已合并定义，不接收发现或 PR 产物 |

模拟决定见 [样本](../examples/discovery-review.json)。源仓配置不存凭据。GitHub 令牌只供维护端使用。

## 只读运行

1. 在根目录执行 `python3 -m unittest discover -s automation`，检查 [策略](policy.json) 和 [Schema](../schemas/policy.schema.json)。修改策略、锁、代码分别经维护 PR 审核。使用 Linux AMD64 正式工具。校验日志须与锁中的版本、提交、目标和两项协议一致。
2. 选择 master 的 Discover packages 手动运行。无参数，始终只读。日常调度需显式设 `DISCOVERY_ACTIVE=true`，每日 UTC 00:17，可能延迟。漏跑后按真实时间恢复，不补发过去的名额。整个发现阶段串行，投稿共用 `registry-submissions`。不要重跑旧尝试，发起新运行。 单次只读验收见[定时检查排查](health.md#schedule)。
3. 空 `test_ids` 使用轮转搜索。受限验收期间只检查明确列出的数字 ID，`DISCOVERY_TEST_ID` 可将范围缩到一个。检查 discovery-report 中的逐项原因、四版样本、定义和聚合，核对剩余名额、预算及游标。单轮上限 500 次、15 分钟，编排预留 30 次，冷却期间停查。历史无法读取、审核状态有歧义或额度不足时禁止写入。
4. 状态保留 14 天。只接受本仓 master 可信工作流的已完成运行。过期、损坏、取消或跨策略状态不会推进游标，失败时仍尊重冷却。无状态时从真实 PR 逐页对账。超过 5 MiB 优先舍弃可重建的历史，报告超过 1 MiB 中止。查看有效 PR、当日机器人投稿和维护者标签。不得直接修改检查点来重置限制。
5. 定时发现保留上游 description 的语言和内容，仅整理空白。未提供简介时保持空白。模型保持关闭，模型建议不能决定类别或覆盖简介。Issue 投稿按上方表单规则处理。

## 投稿开关

- 使用仅安装在本仓的私有 GitHub App，Contents 和 Pull requests 读写，其他写权限关闭。维护者核验安装范围、分支规则、CODEOWNERS 和专用环境只允许 master 后，在 discovery-submission 配置变量 DISCOVERY_APP_ID、密钥 DISCOVERY_PRIVATE_KEY，仓库变量 DISCOVERY_BOT_ID 取 App 机器人账户数字 ID。App 不得加入绕过名单。Contents 权限本身不能限定文件路径。
- 日常策略为 `dry_run=false`、`test_ids=[]`。只在每日正常时段且 `DISCOVERY_ACTIVE=true` 和 `DISCOVERY_WRITE=true` 时提交待审 PR。手动 Discover packages 永不写入。与修复共享每个 UTC 日最多 3 条、同时打开最多 10 条机器人 PR 的额度，收录仍需人工审核合并。
- 开启投稿前先完成只读对账、审查并单独授权。受限测试前关闭日常调度，通过维护 PR 设定 `test_ids` 和 `dry_run=false`，选择其中一个 DISCOVERY_TEST_ID，开启 DISCOVERY_WRITE，由维护者在 master 单独触发 Test reviewed submission。测试结束立即关写入，清除测试 ID。恢复长期投稿需另行确认并清空测试名单。
- 准备步骤先重新验锁、复查官方样本、模拟聚合并检查实际 PR 和目标分支。只有最后一个步骤使用短期安装令牌。Issue 申请和定时发现通过投稿前检查后直接创建待审 PR，不自动批准或合并。受限的手动测试投稿仍创建草稿 PR。提交尾部带有生成运行和定义、样本摘要。必需检查从可信基线独立复核，不执行投稿代码。过期或基线前移时用新运行重新采样，由维护者核清旧 PR 和分支再审核。禁止自动清理分支或修改他人投稿。

## 停用与故障处理

先关 DISCOVERY_WRITE，确认在途作业、远程 bot/discover 分支及真实 PR。已创建 PR 以远程记录为准，关闭和合并不返还当日名额。断线后只有完全一致且从未关联 PR 的孤立分支可补建。冲突、拒绝、旧分支残留交维护者处理。再分别关闭模型、定时和 App 访问，保留审核证据。重新启用从只读运行开始。发布及 `CATALOG_ACTIVE` 保持独立。

若工具校验失败，停止投稿，记录版本及 SHA，保留上次发布。按[退锁流程](README.md)验证旧版可读取当前目录再提维护 PR。v0.4.1 无 discover，回退时保持发现关闭。错误收录用更正或撤包 PR 发布新修订。

## D6 对照运行

分类为 `active`，质量评分为 `report`。分类器使用仓库名、原始简介和 Topics，确定的主类和标签用于生成投稿。未决或冲突的候选交人工复核。所有收录 PR 仍需人工审核合并。质量评分只做独立对照，不扩充候选池、不改变投稿顺序。四版及试聚合通过后才可计分，平台和框架不参与用途交集。未知分数只报告区间。

本次经维护者确认提前启用分类，尚未完成 14 个有效运行日和 30 个独立候选的人工评估。如需恢复旧主题映射，将分类单独切回 `report`，保留质量评分观察模式。详见[切换矩阵](market-modes.md)。

在本仓根目录运行 `python -m unittest discover -s automation` 和 `python automation/market_replay.py`。testdata 中的 34 个仓库、迁移目标和历史计分数据仅用于开发回归，不计入正式观察。正式观察只统计可复查的有效日，手动演练不替代默认分支定时运行。出现旧草稿时须重新取得包含 class_proof 的可信报告。

## 只读对照

仅在正式升级工具锁、通过策略检查后，才可将 classification 或 quality 的 mode 独立设为 report。两个开关都为 off 时不启动 compare 作业。手动触发 discover 不授权投稿，后续定时运行只继承其真实冷却，不继承队列和游标。独立测试投稿工作流沿用专门审批。

扫描复用同一次 inspect 返回的观测，在 discovery-scan 保存 comparison-input.json 和 comparison-catalog.json。review 仍按原规则核验。compare 作业只下载同一运行的 discovery-scan 和 discovery-report，使用恢复前后一致的目录摘要、扫描时间、策略、工具及运行身份做离线对照。没有模型或投稿凭据，不扩池，不新增 GitHub API 采样。已审核的 34 项分类仅覆盖副本中仍匹配的开发基线，不能用于标注新候选。

独立产物 discovery-comparison 保留 14 天，comparison.json 的 actual 是复验后的原顺序，suggested 只模拟固定复验池、固定名额的质量排序，均非实际创建 PR 的记录。双报告时，分类未决或冲突的候选仍可在原池计算质量，保留原主类并清空模拟用途标签，不奖励平台增量。它们单列在 classification_pending，须人工确认，模拟名次不能作为同时启用两项规则时的投稿资格。分类反馈使用 decisions，评分依据见 ranking。缺少整份观测时列出 missing_observations，整批不输出模拟名次。单项计数缺失按分数区间处理。compare 失败时该次对照无效，不修改原审核或写入条件。旧锁回退前先双关闭。

### 发现任务失败时

- 自 Registry CLI 0.4.9 起，对只读 GET 的可重试 DNS 故障依次等待 1、3、8 秒，最多尝试 4 次，仍受原有预算和截止时间约束。每次重新解析并核验地址。域名不存在、证书错误、取消及 API 冷却不会触发这种重试。其他临时读取故障仍最多重试一次。
- `resolver_error` 表示未归类的解析器错误。`no_usable_address` 表示无可用地址。查看 `answers`、`ipv4`、`ipv6`、`non_public`、`already_tried` 和 `cooling` 计数，区分空结果、地址族和过滤原因。日志不记录实际地址。
- 从 0.4.10 起，仅官方源仓库 Actions 的 Registry API 读取器在 `api.github.com` 的 GET 遇到可重试 DNS 错误时，通过 Cloudflare DoH 补查该域名的 A 记录。查询不携带仓库路径、令牌或 Cookie。只使用未过期的公网地址，保留原域名 TLS 校验。不改系统 DNS，不向 DoH 发送原始业务请求。查看 `registry DNS fallback` 中的 `public_answers` 及后续复核结果。
- 搜索分页、整批扫描、身份校验或工具执行失败，以及额度不足和冷却等全局问题仍阻止整批投稿。完整扫描没有候选时可正常成功。
- 复核时，单个候选的上游读取不完整、发行附件摘要变化，或试聚合仅要求重试当前包时，日志和摘要会标明仓库和原因。首次复核将该候选留在队列内退避。定时投稿签发写令牌前仅保留原入选名单中完整通过复核的候选，不从备选名单补位。全部复核失败时任务报错，不签发写令牌。Issue 和受限测试投稿仍须单独通过全部检查。
- 独立对照失败会让整轮标红，原投稿仍由 review 单独授权。核对 submit、实际创建的 PR 和当日名额，不能据此断定没有投稿。失败轮次不计有效日，下一轮沿用上次成功的兼容检查点、尊重冷却并重新对账。不要重跑旧尝试。
