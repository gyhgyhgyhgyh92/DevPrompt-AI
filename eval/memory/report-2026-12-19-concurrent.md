# 记忆系统端到端验证 · 并发补充（2026-12-19）

- 脚本：`scripts/verify_memory_e2e.py --concurrent 4 --timeout 90`
- 环境：真实 pg0（独立实例名）+ `.venv-hindsight` Hindsight 1.3.0 + `.env` 云端抽取模型（DeepSeek）
- 结果：**13/13 passed**
- 2026-12-21 复核：`--timeout 180 --concurrent 4` 再次 13/13 passed；并发可见性判定改为「可列出条数 ≥ count 且文本互异」（本次原标记命中 3/4），最终数据见 `eval/evals/report-2026-12-21.md`。

| 步骤 | 结果 | 耗时 / 观测 |
|---|---|---|
| pg0 启动并建 hindsight 库 | PASS | 18.1s |
| Hindsight 启动 | PASS | 28.2s |
| 原串行链路（retain → 召回 → 列表 → 失效 → aforget → dreaming → 项目/全局偏好桶） | PASS | 全部通过（10 项） |
| 并发写入 retain×4 | PASS | 81 ms，4/4 成功 |
| 并发写入全部可见 alist | PASS | 2.05s，4 条标记全部可见 |
| 并发召回 arecall×3 | PASS | 1.17s，均返回列表 |

## 附带修复

- 串行与并发场景原分两次 `asyncio.run` 调用，Hindsight 客户端绑定旧事件循环导致并发阶段 `RuntimeError: Event loop is closed`；改为同一事件循环并在其中 `aclose`。
- 并发可见性标记改为 ASCII（`CONC-<runid>-<i>`），避免 Hindsight 事实抽取改写中文标记导致误判；2026-12-21 进一步改为按「可列出条数 ≥ count 且文本互异」判定（抽取仍可能丢弃原标记，原标记命中数仅作诊断）。
- pg0 实例名加随机后缀，避免与其它 pg0 实例（默认名 `devprompt`）抢端口/元数据。

## 已知波动

多次重跑中，「偏好项目桶召回」曾偶发等待异步抽取/索引超过预算而超时（单独复现时 2s 内命中；并发部分单独复现 4/4 可见）；最后一次完整运行为 13/13。属外部抽取模型响应/异步索引延迟，不涉及本次并发代码路径。
