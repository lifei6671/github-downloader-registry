# github-downloader-registry

为 GitHub Downloader 提供公开软件仓库元数据。当前用于公开测试。

源头与分类见 [catalog.source.json](catalog.source.json)，每个上游仓库在 [packages](packages) 中只有一条定义。阅读[投稿说明](CONTRIBUTING.md)、[交换格式](schemas/README.md)和[工具锁约定](automation/README.md)。

支持「应用商城」的桌面客户端默认加载官方源。浏览、收录和下载使用本地快照，手动刷新版本时才查询应用仓库。仍使用「软件源」入口的客户端（v0.4.1 起）可在「我的应用」中选择「软件源」→「使用项目源」，核对仓库及目录后确认订阅。这些版本会在下载前向 GitHub 核验版本和附件。

客户端读取 `catalog` 分支根目录的 `catalog.json`。商城还会读取同一提交的 `icons.json`，其中包含图标和可选的 `apps` 数据。发布工具从同一次轮询提取 Star 数、主要语言、检查时间和版本附件，通过 `REGISTRY_MARKET_DATA` 指向的临时文件交给 `registry icons`。工具锁为 0.4.3 至 0.4.5 时仅保留与仓库和发布版本仍匹配的历史数据，首次发布可使用空图标包。

主仓库编译独立的 Registry CLI。本仓库只保存定义和发布配置，按锁定版本下载并核验二进制，无需安装 Go 或检出主仓库。不要将候选文件、采集输入、缓存或二进制提交到 master。

[自动发现与审核](automation/discovery.md)，[桌面投稿样例](examples/README.md)，[维护个人软件源](examples/personal.md)
