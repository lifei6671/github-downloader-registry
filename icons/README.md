# 应用图标

单包定义可省略 `icon_url`。发布器会保留已有图标，缺图时优先查找源码中的打包图标，例如 Tauri 的 src-tauri/icons、Electron 的 build 和 resources、Flutter 的 Windows runner、Wails 的 build/appicon.png，再尝试项目 README。填写地址后优先采集指定文件。远程获取失败时先沿用已有图标，没有缓存再尝试自动采集。图标采集受每轮时间、次数和图标包容量限制。

每轮最多尝试 64 次，显式地址和自动回退分别计数。先补有 `icon_url` 的缺图应用，再自动发现其他缺图应用，最后刷新已有的显式图标。同日再次运行可以接着上次的进度继续。已完成的尝试（含未找到）间隔 24 小时再试，修改地址后可立即重新采集。

允许的 HTTPS 地址格式如下，建议用固定提交代替分支。

- `https://raw.githubusercontent.com/owner/repo/ref/path/icon.png`
- `https://github.com/owner/repo/blob/ref/path/icon.svg`
- `https://github.com/owner/repo/raw/ref/path/icon.png`

文件类型支持 PNG、JPEG、ICO 和静态 SVG。路径段仅使用英文字母、数字、下划线、点和短横线。禁止凭据、端口、查询参数、片段、目录跳转和外部资源引用。采集器只访问 GitHub Raw，不跟随重定向。发布的 `icons.json` 内嵌图像，客户端不访问投稿地址。

## 收录外站图标

维护者先确认图标来源和使用权限，核对文件内容，保存为 `icons/<repository.id>.png` 或 `icons/<repository.id>.svg`，每个文件最多 128 KiB。在下表记录来源。应用定义引用本仓库 master 上的 GitHub 地址，例如 [IINA](../packages/iina/iina.json)。

```json
{
  "icon_url": "https://raw.githubusercontent.com/lifei6671/github-downloader-registry/master/icons/76838017.png"
}
```

校验和发布直接读取对应检出的文件，文件缺失、身份不符或无效时校验失败。新增文件走[维护 PR](../automation/README.md)。普通单包 PR 可以引用已收录的图标。

## 图标来源

| 应用 | 文件 | 来源 |
| --- | --- | --- |
| IINA | [76838017.png](76838017.png) | [IINA 官网图标](https://iina.io/img/icon.png) |
| Typst | [210702427.png](210702427.png) | [Typst 组织头像](https://avatars.githubusercontent.com/typst?s=128) |
| GitHub CLI | [212613049.png](212613049.png) | [GitHub CLI 组织头像](https://avatars.githubusercontent.com/cli?s=128) |
| Glow | [219616873.png](219616873.png) | [Charm 组织头像](https://avatars.githubusercontent.com/charmbracelet?s=128) |
| eza | [671832156.png](671832156.png) | [eza 社区头像](https://avatars.githubusercontent.com/eza-community?s=128) |
| Sentient OS | [1265617033.png](1265617033.png) | [Sentient OS Labs 的 macOS 应用图标](https://raw.githubusercontent.com/Sentient-OS-Labs/sentient-os/8d1dfb6b664eac9c4db064b65b48344569a86e01/Sentient%20OS%20macOS/Assets.xcassets/AppIcon.appiconset/icon_128.png)，原图未修改，[AGPL-3.0](licenses/1265617033.txt) |
| Buzz | [1174789082.png](1174789082.png) | [Block 的 Buzz 应用图标](https://raw.githubusercontent.com/block/buzz/091d026fea013d7d579da064528bde2e29afaa00/web/src/assets/app-icon@3x.png)，原图未修改，[Apache-2.0](licenses/1174789082.txt) |
| 小马错题本 | [1424162608.png](1424162608.png) | [PonyNote 应用图标](https://raw.githubusercontent.com/margrop/wrong-notebook/121c7ab12b4c8eb7cadceca68219b4bb38ec60bf/public/icons/icon.png)，原图未修改，[MIT](licenses/1424162608.txt) |
| FluidVoice | [1061327311.png](1061327311.png) | [FluidVoice 应用图标](https://raw.githubusercontent.com/altic-dev/FluidVoice/233cfb94c718da4d8e6ceb1bfd4b060615f279e9/Sources/Fluid/Assets.xcassets/AppIcon.appiconset/icon-256%401x.png)，原图未修改，[GPL-3.0](licenses/1061327311.txt) |
| OpenSuperWhisper | [928610758.png](928610758.png) | [OpenSuperWhisper 应用图标](https://raw.githubusercontent.com/Starmel/OpenSuperWhisper/c8e6fe79d6851078940f459ab7dbc8ee39e2a97d/OpenSuperWhisper/AppIcon.icns)，取自 ICNS 内嵌的 256 × 256 PNG，原图未修改，[MIT](licenses/928610758.txt) |
| Kaset | [1119794312.png](1119794312.png) | [Kaset 应用图标](https://raw.githubusercontent.com/sozercan/kaset/8e1c0c799c516094ed5f6cd87ec73a449f94374d/Sources/Kaset/Resources/kaset.icns)，取自 ICNS 内嵌的 256 × 256 PNG，原图未修改，[MIT](licenses/1119794312.txt) |
| OpenClaw | [定义](../packages/openclaw/openclaw.json) | [项目图标](https://raw.githubusercontent.com/openclaw/carapace/e00b00baa81ce88840300192342dcc306732d669/brand-kit/openclaw/mascot/openclaw-mascot-128w.png)，OpenClaw 官方品牌包，[MIT](licenses/1103012935.txt) |
| Zed | [定义](../packages/zed-industries/zed.json) | [项目图标](https://raw.githubusercontent.com/zed-industries/zed/653d9b9fb1201edc55902db5996e190e260f720c/crates/zed/resources/app-icon.png)，Zed Industries, Inc.，[GPL-3.0](https://github.com/zed-industries/zed/blob/653d9b9fb1201edc55902db5996e190e260f720c/LICENSE-GPL)，[品牌使用说明](https://zed.dev/brand) |
| Motrix | [定义](../packages/agalwood/motrix.json) | [项目图标](https://raw.githubusercontent.com/agalwood/Motrix/c96ed0e0d2d16d445268cef91838f86d7e0206ef/public/app-icon.png)，Dr_rOot，[MIT](licenses/162279822.txt) |
| FreeCAD | [定义](../packages/freecad/freecad.json) | [项目图标](https://raw.githubusercontent.com/FreeCAD/FreeCAD/ef77154255467131ec8bebc653f466e9c79403ea/src/Main/icon.ico)，[FreeCAD](https://freecad.org) / FreeCAD Project Association，[标志使用说明](https://fpa.freecad.org/handbook/process/logo.html) |
| Rectangle | [定义](../packages/rxhanson/rectangle.json) | [项目图标](https://raw.githubusercontent.com/rxhanson/Rectangle/79a922da41a8ecb19c5844591e19cdd90a9fb67c/Rectangle/Assets.xcassets/AppIcon.appiconset/mac256pts1x.png)，Giovanni Maria Cusaro、Alexander Käßner，[MIT](licenses/193162629.txt) |
| MusicFree | [定义](../packages/maotoumao/musicfree.json) | [项目图标](https://raw.githubusercontent.com/maotoumao/MusicFree/c7ba2797f5c0c4fb9582c9dfd2d8cb826053ad31/android/app/src/main/res/mipmap-xxxhdpi/ic_launcher_round.png)，maotoumao，[AGPL-3.0](https://github.com/maotoumao/MusicFree/blob/c7ba2797f5c0c4fb9582c9dfd2d8cb826053ad31/LICENSE)，[作者的非商业使用说明](https://github.com/maotoumao/MusicFree/blob/c7ba2797f5c0c4fb9582c9dfd2d8cb826053ad31/readme.md) |
| calibre | [定义](../packages/kovidgoyal/calibre.json) | [项目图标](https://raw.githubusercontent.com/kovidgoyal/calibre/b28f7506a3cae09cec1f5a3e45c520f51130dc50/icons/calibre.png)，Kovid Goyal，[GPL-3.0](https://github.com/kovidgoyal/calibre/blob/b28f7506a3cae09cec1f5a3e45c520f51130dc50/COPYRIGHT) |
| HandBrake | [定义](../packages/handbrake/handbrake.json) | [项目图标](https://raw.githubusercontent.com/HandBrake/HandBrake/da3b5c9cb5b740a6e7d57dd256cd7f7e63a60115/gtk/icons/256x256/apps/fr.handbrake.ghb.png)，HandBrake Team，[图形作者](https://github.com/HandBrake/HandBrake/blob/da3b5c9cb5b740a6e7d57dd256cd7f7e63a60115/graphics/AUTHORS.markdown)，[署名和许可](licenses/41215835.txt)，缩略图沿用 [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/) |
| BongoCat | [定义](../packages/ayangweb/bongocat.json) | [项目图标](https://raw.githubusercontent.com/ayangweb/BongoCat/47a73ed1765b13fdd674ec356d51b5b16a6b5a5b/resources/icons/logo-windows.ico)，ayangweb，[Apache-2.0](https://github.com/ayangweb/BongoCat/blob/47a73ed1765b13fdd674ec356d51b5b16a6b5a5b/LICENSE) |
| BCUninstaller | [定义](../packages/bcuninstaller/bulk-crap-uninstaller.json) | [项目图标](https://raw.githubusercontent.com/BCUninstaller/Bulk-Crap-Uninstaller/30da609384c98ba6e35c6530129541ea4ff3970a/source/BulkCrapUninstaller/Resources/logo.ico)，Marcin Szeniak，[Apache-2.0](https://github.com/BCUninstaller/Bulk-Crap-Uninstaller/blob/30da609384c98ba6e35c6530129541ea4ff3970a/Licence.txt)，[NOTICE](licenses/64677873.txt) |
| ContextMenuManager | [定义](../packages/bluepointlilac/contextmenumanager.json) | [项目图标](https://raw.githubusercontent.com/BluePointLilac/ContextMenuManager/55507155dd8e49c7ab4606da97f2af192d590dfe/ContextMenuManager/Properties/AppIcon.ico)，BluePointLilac，[GPL-3.0](https://github.com/BluePointLilac/ContextMenuManager/blob/55507155dd8e49c7ab4606da97f2af192d590dfe/LICENSE) |
| XFM | [定义](../packages/mr-byebye/xfm.json) | [项目图标](https://raw.githubusercontent.com/Mr-ByeBye/XFM/eb6dc325c85f08431a2d42b58f317d3b5ab43f55/assets/icons/xfm.ico)，Mobius，[MIT](licenses/1495274279.txt) |
| CodeNomad | [定义](../packages/neuralnomadsai/codenomad.json) | [项目图标](https://github.com/NeuralNomadsAI/CodeNomad/blob/9856da8913b07638a601a17711ad81eefc1f3f21/images/CodeNomad-Icon.png) |
| Linux | [定义](../packages/torvalds/linux.json) | [Dashboard Icons 收录的 Tux](https://github.com/homarr-labs/dashboard-icons/blob/a3b1928ca23eb004d33577c7473474aeb0d58bef/png/tux.png)，Tux 原作者 Larry Ewing |

以下静态 SVG 是为本目录绘制的非官方图标，用于在小尺寸下辨识工具。

[bat](130464961.svg)、[fzf](13807606.svg)、[delta](193526915.svg)、[coturn](39242894.svg)、[GoogleTest](39840932.svg)、[yq](43225113.svg)、[ripgrep](53631945.svg)。
