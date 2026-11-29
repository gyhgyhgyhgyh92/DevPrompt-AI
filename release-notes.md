<!-- 正文模板：下方占位符由 release.yml 在创建 Release 前用 tag 渲染。
     刻意不交给 release-please 改写——它的块注解会把 `0.3.0-win` 误当 prerelease，
     把安装包文件名改坏（实测 DevPromptAI-0.4.0-x64.exe）。 -->
# DevPrompt AI {{TAG}}

把一句模糊需求，变成带行号与 token 出处、可被 ripgrep 反向验证的工程级提示词。

## 安装包

| 平台 | 产物 | 版本 |
|---|---|---|
| Windows 10+ (x64) | `DevPromptAI-{{VERSION}}-win-x64.exe` | {{TAG}} |
| macOS 11+ (arm64) | `DevPromptAI-{{VERSION}}-mac-arm64.dmg` | {{TAG}} |
| Linux (x86_64) | `DevPromptAI-{{VERSION}}-linux-x86_64.AppImage` | {{TAG}} |

三平台同步构建；**自动更新仅 Windows 提供**，macOS / Linux 仍靠手动覆盖安装。

0.2.0 及更早版本没有更新器，需手动安装 {{TAG}} 一次；之后 Windows 才会自动更新到更高版本。

桌面端与 Web 形态共用同一份业务逻辑与 `~/.devprompt-ai` 数据，可交替使用。

## 未签名说明

项目未购买代码签名证书：

- **Windows**：首次运行可能见 SmartScreen「未知发布商」，点「更多信息 → 仍要运行」。
- **macOS**：`.dmg` 未签名未公证，首次打开需在「系统设置 → 隐私与安全性」中点「仍要打开」。

这属信誉警告而非病毒判定。

## 本次包含

<!-- 逐次发版手写本节；release-please 生成的逐条变更见 CHANGELOG.md 与桌面端「关于与更新」 -->

- 桌面端「设置 → 关于与更新」新增更新日志：可直接查看每个版本改了什么，不必跳转浏览器
- 更新日志走原有的镜像链（ghfast → ghproxy → gh-proxy → GitHub），受限网络下同样可读
- 发版改由 release-please 从 Conventional Commits 生成 Release PR 与 CHANGELOG.md

## 许可

[MIT](https://github.com/gyhgyhgyhgyh92/DevPrompt-AI/blob/master/LICENSE) License。
