# 投稿与审核

1. 在 GitHub 确认仓库公开，取得数字 ID 和规范 owner/name。搜索已有 ID。每个仓库只维护一个 packages/<小写 owner>/<小写 repo>.json 文件。发生转移或改名时保留 ID，迁移路径和定位字段，同名新仓库需重新核验。禁止额外目录、路径穿越、大小写冲突、符号链接及非普通文件。
2. 从 [仅浏览](packages/torvalds/linux.json)、[多产品](packages/localsend/localsend.json)、[版本分组](packages/neovim/neovim.json) 或 [固定版](packages/genymobile/scrcpy.json) 选一个例子。使用 [现有分类](catalog.source.json)，不要提交个人路径、凭据、下载地址、自动下载授权或 display。分类变更和工具锁升级分别审核。
3. 只需编辑这一份定义。对照 [字段约定](schemas/README.md) 和 [单包 Schema](schemas/package.schema.json)。例如给 LocalSend 新增平台时，在原 profiles 中追加一个唯一 ID 的模板，明确写出文件过滤条件，区分 CLI 和桌面文件。模板标签不参加匹配，不能据此保证文件适配。
4. 在仓库根目录用已验工具执行 `github-downloader-registry validate .`。Schema 用于编辑辅助，最终以同版本工具对引用、范围、真实字节数、规则条件及预算的校验为准。身份、完整分页及命中情况由维护者另行核验。

维护者使用可信工具只读检查上游，核对原始 tag、附件 ID、原名、大小、漏选和冲突。以 Neovim 为例，v0.10.3 使用 nvim-linux64.tar.gz，v0.10.4 开始使用 nvim-linux-x86_64.tar.gz，nightly 另按原始标签匹配。边界两侧分别回放，零命中不回退。检查规则未放宽锁定范围、差异和总量预警后再接受。维护时不要执行上游安装包。

普通 PR 限新增或修改一个 JSON 文件。初步反馈只检查路径。必需检查 `registry/validated` 由基线上的只读工作流执行，检查当前 master 和 PR head 的完整 Git 树差异，验证全部包，再单独核验变更仓库并试聚合。普通投稿可以在上一批目录发布期间校验。若 master 已前进，先同步最新 master 再校验。上游限流或附件不完整时应等待后重试。版本分界预览最多取前 5 页和 16 个候选版本，日志中出现 `review_boundaries` 时须人工核对未覆盖边界。合并后在 [发布工作流](.github/workflows/publish.yml) 核对实际发布结果。

机器人生成的[仓库迁移草稿](automation/health.md#仓库改名与转移)仅允许移动同一数字 ID 的定义并同步原仓库图标地址。由独立工作流校验，保留人工合并。

可在定义中填写 `icon_url` 指定 GitHub 仓库内的图标，省略时自动采集。外站图标先由维护者收录到本仓库，再引用对应的 GitHub 地址。参见[图标地址与来源](icons/README.md)。

撤包、批量迁移、源头、Schema、工具或工作流变更单独提交维护 PR，按[维护手册](automation/README.md)审核。

## 复核机器人投稿

[收录申请](README.md#收录标准)达标且通过独立校验后自动合并。未达标、校验失败或超时的申请交人工复核，定时发现与修复 PR 仍需人工审核。

发现投稿只接受单个新增定义。先确认数字 ID 和上游仓库，核对实际软件、许可证、简介、分类和未覆盖平台。逐版核对模板的目标附件与命中集合。正文只作提示，以当前提交绑定的证据和最新 `registry/validated` 为准。历史缺页、产品混淆或新提交都需要重新核验。维护者可拒绝、要求补充或批准后合并。维护者关闭并标记 `rejected` 会暂停该 ID 的自动投稿。普通关闭冷却 30 天。撤包须同时更新排除表。

修复投稿只能修改一份已有定义中的故障模板规则。复核故障指纹、两次到期证据、新旧命中和漏选、分界及精确例外。拒绝时关闭 PR，保留相同故障的抑制记录。合并后还需确认实际发布和下一轮健康检查恢复。参见[健康检查与修复](automation/health.md)。

手动投稿沿用原有路径，无需模型、机器人或自动发现。参见[发现与故障处理](automation/discovery.md)。

## 从桌面端投稿

在软件源编辑器中选择目标仓库默认分支的干净副本，按目标分类编辑，生成投稿文件。核对建议路径和版本测试结果。只提交该文件。参见[可回放样例](examples/README.md)和[个人源初始化说明](examples/personal.md)。
