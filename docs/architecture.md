# 架构说明

## 1. 架构类型

**分层单体（Layered Monolith）+ 旁路缓存（Cache-Aside）+ 热冷分层存储（Hot-Cold Tiering）**

一句话概括：请求先到 Flask，服务层把**实时状态**交给 Redis（内存级），把**持久事实**交给 MySQL（磁盘级）；
Redis 是可从 MySQL 重建的加速层，MySQL 是不可替代的持久层。

```mermaid
flowchart TD
    U[浏览器] -->|HTTP| V[视图层<br/>Jinja2 模板 + Cookie]
    V --> S[实时服务层<br/>昵称占位 / 令牌 / 热窗口 / 限流 / 在线状态]
    V --> P[持久服务层<br/>账号 / 归档 / 审计 / 历史分页]
    S --> R[(Redis 6379<br/>热区)]
    P --> M[(MySQL 8.0<br/>冷区)]
    R -.待归档队列 chat:pending.-> A[归档机制<br/>独立线程批量幂等写入]
    A --> M
    M -.重建/回源.-> R
```

## 2. 分层与职责

| 层 / 组件 | 代码位置 | 承担职责 | 禁止事项 |
|---|---|---|---|
| 视图层 | `templates/`、`static/` | 页面渲染、Cookie 下发与读取、表单校验提示 | 不出现任何 Redis / MySQL 客户端调用 |
| 实时服务层 | `src/realtime.py` | 昵称占位、令牌签发校验、热消息窗口、刷屏判定、在线集合与活跃时间 | 不落库，不做历史分页 |
| 持久服务层 | `src/persist.py` | 账号落库、消息归档、登录审计、历史分页查询 | 不参与毫秒级限流判定 |
| 归档机制 | `src/archiver.py` | 把 Redis 中新增消息批量、幂等地写入 MySQL | 不修改热窗口内容 |
| Redis 热区 | — | 当前会话、最近 200 条消息、在线状态、限流标记 | 不作唯一数据源 |
| MySQL 冷区 | — | 历史消息、账号、审计日志 | 不承担实时判定 |

路由文件 `src/app.py` 只做参数校验与编排，**它的职责是把视图层和存储层隔开**：模板拿到的永远是
已经算好的数据，模板里不可能出现 `redis` 或 `pymysql`。

## 3. 硬性约束的落实

| 约束 | 落实方式 | 代码位置 |
|---|---|---|
| **A1** 视图层不得出现存储调用 | 所有读写经由 `realtime` / `persist`；模板只接收字典 | `src/app.py` 路由层 |
| **A2** 判断加写入必须单条命令 | 昵称用 `SADD` 的返回值判定；限流用 `SET NX EX` 的返回值判定 | `realtime.occupy_nickname`、`realtime.flood_guard` |
| **A3** Redis 不得作为唯一数据源 | 六类 key 逐一标注「能否重建」，见 `data-architecture.md` 第 3 节 | `src/realtime.py` 模块 docstring |
| **A4** 必须说明为什么不能只用 Redis | 见下节 | — |

### A2 为什么不能"先读后写"

```python
# 错误写法：两个并发请求可能都读到 0，然后都执行 SADD
if not r.sismember(KEY_NICK, nickname):
    r.sadd(KEY_NICK, nickname)
```

```python
# 正确写法：SADD 返回 1 表示本次确实新增，返回值本身就是原子的判定结果
if r.sadd(KEY_NICK, nickname) == 1:
    ...  # 抢到了
```

实测：10 线程同时用同一昵称登录，重复 10 轮，每轮只有 1 次成功（`docs/evidence/n1_concurrency.txt`）。

## 4. 为什么不能只用 Redis（A4）

| 维度 | 只用 Redis 会怎样 | 本项目的做法 |
|---|---|---|
| **唯一性约束** | Redis 没有唯一索引。昵称只能靠应用层判断，进程重启或数据被清空后唯一性无从校验，两个用户可能同名并存 | MySQL 的 `uk_nickname` 是最终裁决方；Redis 的 `chat:nick:occupied` 只是加速层，随时可重建 |
| **历史翻查** | 全量消息只能堆在 List 里，翻第 100 页要把前面 2000 条也读出来，且内存随消息量线性增长 | 热窗口只留最近 200 条，更早的历史走 MySQL 的 `idx_sent_at` / `seq` 索引做游标分页 |
| **内存成本** | 消息正文常驻内存。假设 50 人每天 2000 条、每条 200 字节，一年约 146MB，还要叠加 RDB 快照与副本开销 | 内存只保留 200 条热消息（约 40KB），持久化成本落在磁盘 |
| **持久性** | Redis 的 RDB 是异步快照，掉电会丢最后一段写入 | MySQL 的 redo log 保证已提交事务不丢 |

结论：Redis 解决的是**延迟**问题，MySQL 解决的是**事实**问题，二者不可互相替代。
