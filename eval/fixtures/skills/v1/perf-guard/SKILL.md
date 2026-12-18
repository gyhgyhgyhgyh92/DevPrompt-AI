---
name: perf-guard
description: 性能守护 避免重复检索与大对象拷贝
domains: code
---

## 规范条目
- 避免在循环内重复执行全文检索。
- 大对象优先复用，禁止无谓深拷贝。
- 说明改动对时延与内存的影响。
