"""PostgreSQL 基础设施层（2026-11-30 重构）：替代 memory/ 下的 SQLite 实现。

子模块：
- ``pool``：asyncpg 连接池
- ``schema``：业务库 DDL 与版本号
- ``pg0_process``：内嵌 PostgreSQL 实例的生命周期
"""
