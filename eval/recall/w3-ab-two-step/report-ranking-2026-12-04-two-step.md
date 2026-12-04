# F-801 W3 · 两步 LLM 复审 20 例实验（2026-12-04）

> **结论：同轮配对复审前 15/20=75%，复审后 13/20=65%，增益 0、回退 2；未进入全量，代码已回滚。**
> 最终仍保留 P1：`deepseek-flash` + `medium` + 三条 prompt 规则，100 例 **78% / top3 92% / top5 94% / 0 error**。

## 一、实验设计

- 一次额外调用，输出三个字段：
  - `target`：`container`（类/组件/模块）或 `member`（方法/函数/字段）或 `unsure`；
  - `choice`：top5 位置；
  - `confidence`。
- 复审候选行带 `[kind/role]` 与签名，帮助判断容器/成员。
- 类别一致性校验：
  - `target=container` 但 choice 指向成员 → 回退到 top5 中第一个容器；
  - `target=member` 但 choice 指向容器 → 回退到 top5 中第一个成员；
  - 类别内只有 1 个候选 → 直接选它；
  - `unsure` / 低置信 / 调用失败 → 保持第一轮。

## 二、结果

| 指标 | 复审前 | 复审后 |
|---|---|---|
| top1 | **15/20 = 75%** | **13/20 = 65%** |
| top3 | — | 19/20 = 95% |
| top5 | — | 20/20 = 100% |
| error | 0 | 0 |
| 平均耗时 | — | 13.0s/例（含复审） |

- `rerank_gain = 0`，`rerank_loss = 2`；只有 2 例真正应用了复审。
- 类别分布：`member` 12 例、`container` 8 例、`unsure` 0 例。
- 回退案例：
  - `pinia-01`：`defineStore`（正确 top1，函数）→ `DefineStoreOptions`（types.ts）；模型把 `defineStore` 判成了容器；
  - `axios-04`：`InterceptorManager`（正确 top1，类）→ `eject`；模型把该类判成了成员。
- 没有修正任何一条错误 top1。

## 三、根因

“容器/成员”分类本身不可靠：同一 flash 模型对 `defineStore`（函数）判成容器、对 `InterceptorManager`（类）判成成员。类别一旦判错，后续过滤会放大错误，比单步复审更差。

这说明当前 `deepseek-flash` 的语义判断不足以稳定区分类与成员；继续在同一模型上叠加分类/规则不会改变结论。

## 四、决定

- 不跑完整 100 例（20 例配对已明确负收益）。
- 两步复审代码未提交，已从工作区回滚；最终仍是 P1 的 78%。
- 不保留 `RerankOutput.target`、类别过滤、`Candidate.kind`、`path_role`、`parse_retry` 与配对字段。

## 五、下一步建议

- 在“只用 flash”的约束下，建议**停止继续调优**，接受 78%。
- 若允许更强模型（pro）或提供目标文件上下文/调用关系，可再尝试“分类 + 选择”；否则同类实验大概率重复负收益。
- 任何新方案继续使用同轮 before/after 配对，20 例为负就不进入全量。

## 六、产物

- 20 例 JSON：`report-ranking-2026-12-04-real.json`
- 最终 P1 报告：`../w3-full-2026-12-04-p1/report-ranking-2026-12-04-p1.md`
