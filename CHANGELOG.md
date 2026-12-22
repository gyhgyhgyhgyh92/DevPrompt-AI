# Changelog

## [0.5.0](https://github.com/gyhgyhgyhgyh92/DevPrompt-AI/compare/v0.4.0...v0.5.0) (2026-12-22)


### Features

* **agent:** 纯回答路由、技能证据与权限/记忆加固 ([e8c1089](https://github.com/gyhgyhgyhgyh92/DevPrompt-AI/commit/e8c1089edec9b15f02ffaaf69668f28cccda7cfc))
* **api:** 新增多标注人校准入口并同步评测/可观测性契约 ([57a3c03](https://github.com/gyhgyhgyhgyh92/DevPrompt-AI/commit/57a3c03c60d0ce1650394ab093e090ff51a8f0e8))
* **api:** 暴露评测接口与 7xxx 错误码契约 ([c932128](https://github.com/gyhgyhgyhgyh92/DevPrompt-AI/commit/c932128e4ea7ebd1ed8fe8af19fbb19b810ed363))
* **desktop:** electron-builder 三目标打包与 Hindsight 运行时验收 ([871955a](https://github.com/gyhgyhgyhgyh92/DevPrompt-AI/commit/871955a7707535e09ad6a47f3837339da3871ef3))
* **evals:** 接入 promptfoo 与评测 CLI、种子任务集 ([030f6f0](https://github.com/gyhgyhgyhgyh92/DevPrompt-AI/commit/030f6f01571c3558b240b7cd97f06fbf483cd25c))
* **evals:** 评测任务集、证据回放与判定校准 ([09e7e74](https://github.com/gyhgyhgyhgyh92/DevPrompt-AI/commit/09e7e746af742ddcffe0c8181108e4cfb57ae719))
* **eval:** 确定性方案质量校验、Judge rubric v2 与多标注人校准 ([fd6a2bf](https://github.com/gyhgyhgyhgyh92/DevPrompt-AI/commit/fd6a2bf0091cfcb67d763713c6f4efcb6a248661))
* **memory:** Hindsight 双层记忆——适配器、dreaming 三阶段与 MCP 工具 ([bd37718](https://github.com/gyhgyhgyhgyh92/DevPrompt-AI/commit/bd3771899c8e981160aebd8e14302b22dca68bf7))
* **memory:** 收口 Hindsight 双层记忆与管理端点 ([c046cc0](https://github.com/gyhgyhgyhgyh92/DevPrompt-AI/commit/c046cc0ae652538903088bc62a35f9035657ff96))
* **rag:** 代码语义召回与历史方案复用 ([bd4c569](https://github.com/gyhgyhgyhgyh92/DevPrompt-AI/commit/bd4c5699ffd5f1e8aa0f40305b5d31debd496b66))
* **ranking:** 增加 top5 确定性重排 ([e565146](https://github.com/gyhgyhgyhgyh92/DevPrompt-AI/commit/e5651468ef7e41a20858ecdf0817057b274f457e))
* **ranking:** 增加同名/类组件/实现文件优先级规则 ([2e79642](https://github.com/gyhgyhgyhgyh92/DevPrompt-AI/commit/2e79642eeec8f5644caf75734a00a7f8736d1427))
* **storage:** PostgreSQL 唯一后端，SQLite 存储整体退场 ([b69b359](https://github.com/gyhgyhgyhgyh92/DevPrompt-AI/commit/b69b3597a6a55c56cc5e15aa910d31a12baa78d8))
* **web:** 可观测性页面新增评测面板 ([0eb8393](https://github.com/gyhgyhgyhgyh92/DevPrompt-AI/commit/0eb83939f653b7f829ed15f8cfe60f913cd2a5d5))
* **web:** 评测校准面板与设置/契约同步 ([5f98d39](https://github.com/gyhgyhgyhgyh92/DevPrompt-AI/commit/5f98d39de4ea68531baa5e579240cf55f9388609))


### Bug Fixes

* **eval:** 修正 W3 top5 统计并补充 rank_position ([313ab35](https://github.com/gyhgyhgyhgyh92/DevPrompt-AI/commit/313ab356986ca0fe1e8f20af0bf49cb4d91c4f34))
* **memory:** Hindsight 子进程整树回收，杜绝强杀后孤儿 ([411894c](https://github.com/gyhgyhgyhgyh92/DevPrompt-AI/commit/411894c1ce7489086eabf2b52eb26e76937d88e2))
* **quality:** 清理 Ruff/mypy 基线并统一格式 ([7b78266](https://github.com/gyhgyhgyhgyh92/DevPrompt-AI/commit/7b7826681a6bd65f9a7aaa4c9447c6b83ab1bb9f))
* **ranking:** 容忍部分排序并按原序补齐缺失候选 ([15f0217](https://github.com/gyhgyhgyhgyh92/DevPrompt-AI/commit/15f02170358a79ab415863802432123b909aa61e))
* **ranking:** 明确要求排序输出覆盖全部候选 ([0f4935a](https://github.com/gyhgyhgyhgyh92/DevPrompt-AI/commit/0f4935a9c20628bb8faccc5fa4949d81d6ad222f))


### Code Refactoring

* **i18n:** 清理剩余硬编码中文 ([5ecddbe](https://github.com/gyhgyhgyhgyh92/DevPrompt-AI/commit/5ecddbe5bcc5725e5a47c731d2d2a360c48134af))
* **llm:** 回答路径携带最近一轮消息 ([6ba2f38](https://github.com/gyhgyhgyhgyh92/DevPrompt-AI/commit/6ba2f3880a6f5d9794309b32726eed54eeb71c20))
* **reflection:** 移除 agentmemory 经验旁路，项目记忆由 Hindsight 接管 ([050f74d](https://github.com/gyhgyhgyhgyh92/DevPrompt-AI/commit/050f74dfeae31952308def98fdde43d814c2d1b3))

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
