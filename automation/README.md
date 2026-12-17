# 工具版本锁

正式锁为本目录 tool-version.json，字段见 [Schema](../schemas/tool-version.schema.json)。D1 使用隔离预览锁，尚无可公开取件的正式 Registry CLI，勿在 master 放入测试锁、二进制或候选目录。

维护者独立审核工具升级。来源固定为 lifei6671/github-downloader 的正式发行附件，tag 必须等于 v 加 version，commit 必须等于构建提交，附件文件名中的版本和目标平台也要一致。每个平台的 SHA-256 从受信任构建记录独立核对。禁止从投稿目录读取锁、工具路径、脚本或取件地址。

先校验最终文件的字节摘要，再赋予执行权限，运行 version 对照 version、commit、platform、schema_version 和 match_version。任何缺失或不一致立即停止。缓存命中也重验，不能改用 latest、源码编译或未验证的备份。D2 再接入正式取件与发布。
