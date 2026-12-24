# github-downloader-registry

为 GitHub Downloader 提供公开软件仓库元数据。应用商城尚未对用户开放。

想收录一款应用？[填写收录申请](https://github.com/lifei6671/github-downloader-registry/issues/new?template=submit-app.yml)即可，无需编写 JSON 或 Fork 仓库。

保留标题开头的 `[收录]`，填写应用名和公开 GitHub 仓库地址，例如 `https://github.com/iina/iina`。提交前请先查找[已收录应用](packages)和[待审 PR](https://github.com/lifei6671/github-downloader-registry/pulls)。

分类、简介和图标可以留空。自动投稿启用后，机器人在分类依据不足时参考[已有分类](catalog.source.json)的名称或 ID。合规的单行简介和本项目 GitHub 图片地址会写入待审 PR，维护者可以对照原简介和建议审核。详见[建议处理规则](automation/discovery.md#issue-自动投稿)。

机器人只为达到 500 Star 且通过其他检查的申请创建待审 PR，经独立校验后由维护者审核。低于 500 Star 或无法确认 Star 数时，申请保留在 Issue 中等待人工审核。需要自行调整版本和平台规则时，可以用 AI 或 CLI 生成单包投稿。

用户推荐每天最多创建 20 条 PR，与自动发现和修复的每日 3 条额度分开计算。所有机器人 PR 合计最多同时在审 10 条。

如果机器人回复已排队，请保持申请开放。审核期间源仓库或发布目录变化时，下次定时检查会重新审核，连续最多重试 3 次。因名额用尽排队时，系统从北京时间次日 08:00 起按申请顺序重试，名额仍满时继续等待，无需重复提交。修改排队中的申请后，请关闭再重开以重新审核。

## 让 AI 帮你投稿

把第一行的链接换成你想收录的项目，再将整段复制给能访问 GitHub 和运行命令的 AI 编程助手。默认先给你看草稿。

```text
请帮我把 https://github.com/OWNER/REPO 收录到 lifei6671/github-downloader-registry。

1. 以源仓库最新 master 为基线，阅读 CONTRIBUTING.md、catalog.source.json、
   schemas/README.md 和 .github/pull_request_template.md。核对上游公开仓库的数字 ID
   和规范名称，按 ID 查重，并检查是否已有投稿 PR。重复时给我现有链接，停止新增。
2. 根据上游项目说明填写应用名和简短中文简介，从现有分类中选一个，补充相关标签。
   默认跟踪最新稳定版，图标交给发布器自动采集，不要填第三方图片地址。
3. 按源仓库 master 的 automation/tool-version.json 核对 Registry CLI 的版本和 SHA-256。
   先运行 registry add --help 和 registry validate .，不支持 add 或 icon_url 时停止并说明原因。
   用 registry add 生成草稿，检查近期稳定版的完整附件列表，
   核对各平台、架构、安装包与便携版，排除签名、校验文件和调试包。不要运行附件。
   只为实际验证过的文件生成规则。没有可用附件、历史不足或有歧义时告诉我，
   列出未覆盖的情况，让我决定是否只收录为可浏览应用。不要猜测。
4. 只新增 packages/<小写 owner>/<小写 repo>.json，在源仓库根目录运行已核验工具的
   validate .，检查差异仅有该文件。不要提交工具、缓存、报告、生成的目录或凭据。
5. 给我看文件差异和 PR 草稿，按模板列出上游链接、数字 ID、分类、目标分支基线、
   工具版本、实际测试的版本和命中文件，以及未验证项。无法联网或验证时说明原因。
   等我确认后再从独立分支提交这一个文件，向源仓库 master 发起草稿 PR，返回链接。
```

## 不用 AI，生成投稿草稿

如果桌面端有「软件源」编辑器，可以从「我的应用」或公开仓库添加软件，核对版本和附件，再[导出单包投稿文件](CONTRIBUTING.md#从桌面端投稿)。

### 用 Registry CLI 添加应用

Registry CLI 从 [v0.4.8](https://github.com/lifei6671/github-downloader/releases/tag/v0.4.8) 起支持 `add` 和 `icon_url`。

按[工具锁](automation/tool-version.json)的 repository 和 tag 下载对应平台附件，按[说明](automation/README.md)核验。新版本从[本仓库发行页](https://github.com/lifei6671/github-downloader-registry/releases)下载，历史版本 v0.4.1 至 v0.4.10 仍在[主仓库](https://github.com/lifei6671/github-downloader/releases)。下文用 `registry` 代指已核验的可执行文件路径。在源仓库最新 `master` 的干净副本根目录运行，替换为尚未收录的项目地址。

```sh
registry add --help
registry validate .
registry add https://github.com/OWNER/REPO
```

输入分类 ID 或列表序号，检查各平台的附件和未覆盖项。数字与分类 ID 冲突时优先匹配 ID，输入 `#1` 可明确选择第一项。

输入 `e` 可修改名称、简介、标签、图标和保留的模板。编辑时回车保留原值，简介、标签或图标输入 `-` 可清空该字段。清空图标后恢复自动采集。在预览页输入 `y` 确认保存，等待输入时可按 Ctrl+C 取消。

只生成一个文件，已有定义不会被覆盖。要保留自己的编辑，请执行 `registry validate .` 后按 [PR 模板](.github/pull_request_template.md)发起单文件 PR。

可用 `--browse` 明确选择只浏览，或用 `--category video --yes` 跳过交互。`--pr` 额外生成预填仓库地址的申请链接。提交链接中的 Issue 后，机器人独立采集并在检查通过后发起待审 PR，不会上传你的本地文件。两种投稿途径选一种即可。

更多示例见[投稿说明](CONTRIBUTING.md)和[字段约定](schemas/README.md)。

## 使用软件源

应用商城开放后，浏览、收录和下载使用本地快照。

客户端读取 `catalog` 分支根目录的 `catalog.json`。商城还会读取同一提交的图标和可选的 `apps` 数据。大包根据 [分片索引](automation/README.md#商城图标与应用资料分片) 加载，保留 `icons.json` 供旧客户端使用。发布工具从同一次轮询提取 Star 数、主要语言、检查时间和版本附件，通过 `REGISTRY_MARKET_DATA` 指向的临时文件交给 `registry icons`。

主仓库编译独立的 Registry CLI。本仓库只保存定义和发布配置，按锁定版本下载并核验二进制，无需安装 Go 或检出主仓库。不要将候选文件、采集输入、缓存或二进制提交到 master。

[自动发现与审核](automation/discovery.md)，[桌面投稿样例](examples/README.md)，[维护个人软件源](examples/personal.md)
