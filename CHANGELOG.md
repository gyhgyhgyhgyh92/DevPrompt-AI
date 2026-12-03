# Changelog

## [Unreleased]

### Features

* **memory:** Hindsight 双层记忆、记忆管理面板与 MCP 记忆工具（search/get/forget）
* **storage:** PostgreSQL/pg0 单库承载业务表与记忆引擎，SQLite 退场
* **context:** 消息级压缩、Query 结构化改写、断点恢复与 Trace token/model 维度

### Bug Fixes

* **contract:** 同步 memory 端点 OpenAPI 与前端生成契约
* **quality:** 清理 Ruff/mypy 基线，修复 service 类型与前端格式
* **docs:** 收口单套 B 输出口径与历史计划台账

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
