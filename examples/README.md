# 桌面导出与投稿演练

以 c0ba682 为目标基线，使用 [工具锁](../automation/tool-version.json) 中的 0.4.1。不要运行样例所指软件。以下三个文件只改示例名称，均位于发布输入目录外。请在独立干净副本中一次演练一个，复制后去掉路径前缀 `examples/submissions/`，再执行 `registry validate .`。演练不提交真实 PR。

| 示例 | 审核重点 |
| --- | --- |
| [Linux](submissions/torvalds/linux.json) | 只浏览仓库，允许无发行版，不宣称已安装 |
| [scrcpy](submissions/genymobile/scrcpy.json) | 绑定 Release ID、标签、单个附件和摘要。资源不一致则停止 |
| [Neovim](submissions/neovim/neovim.json) | 对比版本区间两侧和例外标签，核验完整附件集合 |

自动复验可用 `python examples/check.py /path/to/registry`。脚本先比对平台附件摘要和版本，再在临时目录覆盖单个定义，逐项验证以下反例。通过后仍需走[投稿流程](../CONTRIBUTING.md)的在线核验。

| 从有效单包开始，每次只做一个改动 | 应有结果 |
| --- | --- |
| 放在错误的仓库路径，或使用大写目录名 | 路径不符 |
| 顶层添加 `display`，或直接复制完整清单 | 包协议拒绝 |
| 将 category_id 改为不存在的值 | 目标分类校验失败 |
| 同时改动工作流或第二个包 | 单文件检查拒绝，见 automation/test_registry.py |

## 与作者端互验

完整清单用于读者导入。维护目录包含静态源文件和独立包定义。投稿文件只含一个包对象。作者端通过主仓 TestAuthorRoundTrip 生成独立的演练目录，不含真实凭据。将三个导出物和相同的离线观察样本交给未装 Go 的验证环境，执行 `python examples/check.py /path/to/registry /path/to/fixture`。保留原始换行，禁止手工格式化。脚本在副本中验证投稿内容并用固定工具回放，检查初始修订、重复构建、差异与字节一致性。仅限离线样本，不能作为上游实时可用性证据。
