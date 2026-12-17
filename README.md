# github-downloader-registry

为 GitHub Downloader 提供公开软件仓库元数据。当前是 D1 样本，尚未启用在线发布。

源头与分类见 [catalog.source.json](catalog.source.json)，每个上游仓库在 [packages](packages) 中只有一条定义。阅读[投稿说明](CONTRIBUTING.md)、[交换格式](schemas/README.md)和[工具锁约定](automation/README.md)。

主仓库负责编译独立的 github-downloader-registry，维护者校验二进制后直接运行，无需安装 Go 或检出主仓库。候选文件、采集输入、诊断和预览工具均存放在维护目录之外。订阅者后续读取发布分支上的 catalog.json。
