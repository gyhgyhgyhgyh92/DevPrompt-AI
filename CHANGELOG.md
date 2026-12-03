# Changelog

## [0.5.0](https://github.com/gyhgyhgyhgyh92/DevPrompt-AI/compare/v0.4.0...v0.5.0) (2026-12-03)


### Features

* **memory:** Hindsight 双层记忆——适配器、dreaming 三阶段与 MCP 工具 ([bd37718](https://github.com/gyhgyhgyhgyh92/DevPrompt-AI/commit/bd3771899c8e981160aebd8e14302b22dca68bf7))
* **storage:** PostgreSQL 唯一后端，SQLite 存储整体退场 ([b69b359](https://github.com/gyhgyhgyhgyh92/DevPrompt-AI/commit/b69b3597a6a55c56cc5e15aa910d31a12baa78d8))


### Bug Fixes

* **memory:** Hindsight 子进程整树回收，杜绝强杀后孤儿 ([411894c](https://github.com/gyhgyhgyhgyh92/DevPrompt-AI/commit/411894c1ce7489086eabf2b52eb26e76937d88e2))


### Code Refactoring

* **reflection:** 移除 agentmemory 经验旁路，项目记忆由 Hindsight 接管 ([050f74d](https://github.com/gyhgyhgyhgyh92/DevPrompt-AI/commit/050f74dfeae31952308def98fdde43d814c2d1b3))

## [0.4.0](https://github.com/gyhgyhgyhgyh92/DevPrompt-AI/compare/v0.3.0...v0.4.0) (2026-11-29)


### Features

* **changelog:** 桌面端更新日志面板与 release-please 发版流程 ([aee3f9a](https://github.com/gyhgyhgyhgyh92/DevPrompt-AI/commit/aee3f9adaebc7a1928f5a8aa3d74bb53ac752d0d))


### Bug Fixes

* **frontend:** 修正更新日志相关文件的 prettier 格式 ([63a7dff](https://github.com/gyhgyhgyhgyh92/DevPrompt-AI/commit/63a7dff7d0fca1ecb4975b203ca977d936914e68))
* **release:** Release 正文改为模板渲染，避免 release-please 改坏安装包文件名 ([b7d630c](https://github.com/gyhgyhgyhgyh92/DevPrompt-AI/commit/b7d630c43882d17f9b14db3431011ee40a13a21c))

## [0.3.0](https://github.com/gyhgyhgyhgyh92/DevPrompt-AI/compare/v0.1.0...v0.3.0) (2026-11-27)


### Features

* **desktop:** 接入 Windows 自动更新（electron-updater + 镜像双源）
* **web:** 设置中心新增关于与更新页与状态栏更新徽标
* **reflection:** 采集澄清回答偏好信号
* **context:** 压缩决策接入缓存命中率与压力信号
* **web:** 设置中心新增「自进化」页与侧车连通状态
* **reflection:** 接入 agentmemory 经验库并在生成前注入历史经验

### Bug Fixes

* **desktop:** 收紧 asar 收录范围，修复安装包体积翻倍
* **desktop:** 修复桌面端文件夹选择器被扩展守卫误拦
