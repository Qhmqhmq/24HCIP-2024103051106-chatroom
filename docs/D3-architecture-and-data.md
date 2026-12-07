# D3 架构与数据架构说明

> 项目：24HCIP-2024103051106-chatroom
> 架构类型：分层单体（Layered Monolith）+ 旁路缓存（Cache-Aside）+ 热冷分层存储（Hot-Cold Tiering）
> 相关文件：[architecture.md](architecture.md)、[data-architecture.md](data-architecture.md)、[01_schema.sql](../sql/01_schema.sql)

## 1. 架构图

一句话概括：请求先到 Flask，服务层把**实时状态**交给 Redis（内存级），把**持久事实**交给 MySQL（磁盘级）；Redis 是可从 MySQL 重建的加速层，MySQL 是不可替代的持久层。

```mermaid
flowchart TB
    U[浏览器] -->|HTTP| V[视图层<br/>Jinja2 + Cookie]

    subgraph APP[Flask 分层单体]
        V --> S[实时服务层<br/>Redis 读写]
        V --> P[持久服务层<br/>MySQL 读写]
        A[归档线程<br/>批量幂等落库]
    end

    S <-->|热窗口 / 令牌 / 在线状态| R[(Redis 热区<br/>最近 200 条)]
    P <-->|账号 / 历史 / 审计| M[(MySQL 冷区<br/>权威持久层)]
    S -.待归档队列 chat:pending.-> R
    R -.BRPOP 消费.-> A
    A -->|INSERT IGNORE 幂等归档| M
    M -.重建 / 回源.-> R
```

### 1.1 分层与职责

| 层 / 组件 | 代码位置 | 承担职责 | 禁止事项 |
|---|---|---|---|
| 视图层 | `templates/`、`static/` | 页面渲染、Cookie 下发与读取、表单校验提示 | 不出现任何 Redis / MySQL 客户端调用 |
| 实时服务层 | `src/realtime.py` | 昵称占位、令牌签发校验、热消息窗口、刷屏判定、在线集合与活跃时间 | 不落库，不做历史分页 |
| 持久服务层 | `src/persist.py` | 账号落库、消息归档、登录审计、历史分页查询 | 不参与毫秒级限流判定 |
| 归档机制 | `src/archiver.py` | 把 Redis 新增消息批量、幂等地写入 MySQL | 不修改热窗口内容 |
| Redis 热区 | — | 当前会话、最近 200 条消息、在线状态、限流标记 | 不作唯一数据源 |
| MySQL 冷区 | — | 历史消息、账号、审计日志 | 不承担实时判定 |

路由文件 `src/app.py` 只做参数校验与编排，负责把视图层与存储层隔开；模板拿到的永远是已经算好的数据。

### 1.2 架构硬性约束

| 约束 | 落实方式 | 代码位置 |
|---|---|---|
| **A1** 视图层不得出现存储调用 | 所有读写经由 `realtime` / `persist`；模板只接收字典 | `src/app.py` 路由层 |
| **A2** 判断加写入必须单条命令 | 昵称用 `SADD` 返回值判定；限流用 `SET NX EX` 返回值判定 | `realtime.occupy_nickname`、`realtime.flood_guard` |
| **A3** Redis 不得作为唯一数据源 | 每个 key 标注「能否重建」，见第 4 节 | `src/realtime.py` 模块 docstring |
| **A4** 必须说明为什么不能只用 Redis | 唯一性、历史翻查、内存成本、持久性四点，见 5.6 | 本文档 5.6 |

## 2. 六条数据流向

### 路径 1 登录

- **触发**：`POST /login`，提交昵称
- **经过**：视图层校验长度（1–32 字符）→ `realtime.occupy_nickname`（`SADD chat:nick:occupied`）→ `persist.create_account`（`INSERT account`）→ `realtime.issue_token`（`SET chat:token:<token> EX 1800`）→ `realtime.mark_online`（`SADD chat:online` + `HSET chat:active`）→ `persist.audit` 写审计
- **存储**：Redis 写 3 类 key，MySQL 写 2 张表
- **昵称如何判定重复**：`SADD` 返回 0 视为已占用；再查 `account` 表确认——表里没有（Redis 脏数据）则清占位后重抢一次，表里有则直接 409
- **令牌与 Cookie**：32 字节随机串存 Redis，1800 秒过期；Cookie 只存令牌本身（`HttpOnly`）
- **失败分支**：MySQL 插入失败（唯一键冲突）→ `SREM` 回滚占位 → 返回 409，避免昵称被永久锁死

### 路径 2 发送消息

- **触发**：`POST /send`
- **顺序**：
  1. 内容非空与长度校验（≤500 字）
  2. 限流 `SET chat:flood:<昵称>:<内容摘要> NX EX 120`
  3. `INCR chat:seq` 取全局序号
  4. 一个 pipeline：`LPUSH chat:hot` + `LTRIM 0 199` + `RPUSH chat:pending`
  5. `HSET chat:active` 刷新活跃时间
- **何时返回成功**：第 4 步 pipeline 执行完立即返回，此时 MySQL 还没有这条数据
- **归档时机**：`archiver` 线程 `BRPOP chat:pending`，攒批后 `INSERT IGNORE` 写 `message`
- **失败分支**：限流命中返回 429 并带剩余秒数；归档失败则把消息原样 `RPUSH` 回队列重试

### 路径 3 读热消息

- **触发**：`GET /chat`
- **存储**：`LRANGE chat:hot 0 19` 取 20 条，反转后渲染
- **为空时回源**：查 `message` 表最近 200 条，`rebuild_hot` 回填后再取 20 条显示
- **边界**：只回填 200 条，绝不把全量历史灌回内存（Cache-Aside 边界）

### 路径 4 读历史消息

- **触发**：`GET /history?before=<seq>`
- **存储**：只走 MySQL，`WHERE seq < ? ORDER BY seq DESC LIMIT 20`
- **分页方式**：按 `seq` 游标翻页，不用 `OFFSET`，避免深翻页扫描前 N 条
- **为什么不走缓存**：历史消息访问频次低、数据量大，进缓存只会挤掉热数据，命中率极低

### 路径 5 在线用户与登出

- **存储**：`chat:online`（Set）存成员，`chat:active`（Hash）存昵称 → 最近活跃毫秒时间戳
- **超时判定**：`janitor` 线程每 30 秒扫描一次，超过 600 秒没有活跃记录的成员从两个结构移除，并补一条 `logout` 审计（IP 记为 `timeout`）
- **登出清理**：`SREM chat:online`、`HDEL chat:active`、`DEL chat:token:<token>`、写 `audit_log`、清 Cookie

### 路径 6 故障分支

| 故障 | 现象 | 降级 / 恢复 |
|---|---|---|
| 清空 Redis | 所有人被踢回登录页；热消息为空；在线人数归零 | 运行 `scripts/rebuild_redis.py`：昵称集合、最近 200 条热消息、序号计数器全部从 MySQL 重建，对账差异为 0 |
| MySQL 不可用 | 登录失败（无法落库），`/history` 返回 503 并提示「历史消息暂不可用」 | 热窗口仍可读可写，聊天不中断；MySQL 恢复后归档线程自动重连并追平队列积压 |
| 归档线程停摆 | `chat:pending` 持续增长 | 队列不丢数据，线程恢复后批量补写；重复投递被 `uk_idem_key` 丢弃 |
| 发送后进程被杀 | 队列里未消费的消息丢失 | 丢失窗口 = 最后一次归档到进程被杀之间的消息，实测 P95 归档时延 1ms，窗口极小 |

## 3. MySQL 表清单

建库建表脚本：[01_schema.sql](../sql/01_schema.sql)

| 表 | 关键字段 | 约束 | 作用 |
|---|---|---|---|
| `account` | `nickname`, `status`, `created_at`, `last_login_at` | **`uk_nickname` 唯一** | 昵称唯一性的最终裁决 |
| `message` | `idem_key`, `nickname`, `seq`, `content`, `sent_at`, `created_at` | **`uk_idem_key` 唯一**、`idx_sent_at`、`idx_nickname_seq`、`idx_seq` | 历史消息权威源，幂等归档 |
| `audit_log` | `nickname`, `action`, `ip`, `created_at` | `idx_nickname_time` | 登录 / 登出留痕 |

## 4. Redis key 清单

统一前缀 `chat:`，全部登记如下：

| key | 类型 | 用途 | 过期策略 | 能否重建 |
|---|---|---|---|---|
| `chat:nick:occupied` | Set | 昵称原子去重 | 不过期 | 能，从 `account` 全量重建 |
| `chat:token:<token>` | String | 登录态校验 | 1800 秒，每次访问续期 | 不能，需重新登录 |
| `chat:hot` | List | 最近消息顺序读写 | `LTRIM 0 199` 控长，不设过期 | 能，从 `message` 最近 200 条重建 |
| `chat:online` | Set | 在线人数与成员判断 | 靠定时清理 | 不能，属易失状态 |
| `chat:active` | Hash | 昵称 → 最近活跃时间 | 靠定时清理 | 不能，属易失状态 |
| `chat:flood:<昵称>:<摘要>` | String | 重复内容判定 | 120 秒 | 不需要 |
| `chat:pending` | List | 待归档队列 | 靠消费 | 不能，丢了即丢消息 |
| `chat:seq` | String | 全局递增序号 | 不过期 | 能，从 `MAX(message.seq)` 重建 |

## 5. 一致性策略

### 5.1 读：旁路缓存（Cache-Aside）

先读 Redis，未命中或为空才回源 MySQL，且回填只写最近 200 条，不得把全量历史灌回内存。

### 5.2 写：写后异步落库（Write-Behind）

请求只写 Redis 并立即返回，归档线程批量落 MySQL。
收益：发送接口 P95 27.5ms，不随 MySQL 压力波动；
代价：最多丢一个归档周期内的消息，实测 P95 1ms、最大 8ms。

### 5.3 幂等

消息的幂等键（UUID）在 Redis 消息体与 MySQL `uk_idem_key` 中共用同一值，重复归档必然被唯一索引丢弃。

### 5.4 唯一性

Redis 的 `chat:nick:occupied` 只是加速层；MySQL 的 `uk_nickname` 是最终裁决方。MySQL 写入失败会回滚 Redis 占位。

### 5.5 关联与分页

两库用昵称做逻辑关联，**不建外键、不做跨库 JOIN**；`message` 表冗余存昵称，读历史时不需要关联 `account`。历史分页按 `seq` 游标进行。

### 5.6 为什么不能只用 Redis

| 维度 | 只用 Redis 会怎样 | 本项目的做法 |
|---|---|---|
| 唯一性约束 | Redis 没有唯一索引，只能靠应用层判断；重启或清空后唯一性无从校验 | MySQL 的 `uk_nickname` 是最终裁决方，Redis 集合可随时重建 |
| 历史翻查 | 全量消息堆在 List 里，翻第 100 页要读出前面 2000 条，内存随消息量线性增长 | 热窗口只留 200 条，更早历史走 MySQL 的 `seq` 索引游标分页 |
| 内存成本 | 消息正文常驻内存，一年可达上百 MB，还要叠加 RDB 快照开销 | 内存只保留 200 条热消息，持久化成本落在磁盘 |
| 持久性 | RDB 是异步快照，掉电会丢最后一段写入 | MySQL redo log 保证已提交事务不丢 |

### 5.7 恢复与降级

- **Redis 被清空**：`scripts/rebuild_redis.py` 重建昵称集合、最近 200 条、序号计数器，并输出对账结果。
- **MySQL 不可用**：`/history` 降级提示，热窗口照常读写；恢复后归档线程自动重连并追平。
- **归档中断**：失败即回灌 `chat:pending`，唯一索引兜底防重复。

### 5.8 本次实测结果

| 编号 | 项目 | 结果 |
|---|---|---|
| N1 | 并发昵称唯一 / 限流准确 | 10 线程 × 10 轮，**20/20 PASS** |
| N2 | 发送接口响应 | P95 **27.5ms**（≤100ms），前后 100 条无明显增长 |
| N3 | 落地时延 | P95 **1ms**，最大 8ms（≤3s） |
| F7 | 热窗口容量 | 稳定 **200** 条 |
| N4 | 清空 Redis 重建 | 70 昵称 / 200 条 / seq 3096，**对账差异 0** |
