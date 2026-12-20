# github-downloader-registry

为 GitHub Downloader 提供公开软件仓库元数据。当前用于公开测试。

源头与分类见 [catalog.source.json](catalog.source.json)，每个上游仓库在 [packages](packages) 中只有一条定义。阅读[投稿说明](CONTRIBUTING.md)、[交换格式](schemas/README.md)和[工具锁约定](automation/README.md)。

在 GitHub Downloader v0.4.1 及以上版本的「我的应用」中打开「软件源」，选择「使用项目源」，核对仓库及目录后确认订阅。客户端读取 `catalog` 分支根目录的 `catalog.json`。支持应用商城的版本还会读取同一提交的 `icons.json`，用于展示项目图标、Star 数量、主要语言和版本附件。列表可离线浏览。下载前仍会向 GitHub 核验真实版本与附件。

主仓库编译独立的 Registry CLI。本仓库只保存定义和发布配置，按锁定版本下载并核验二进制，无需安装 Go 或检出主仓库。不要将候选文件、采集输入、缓存或二进制提交到 master。

[自动发现与审核](automation/discovery.md)，[桌面投稿样例](examples/README.md)，[维护个人软件源](examples/personal.md)
