# 数据架构说明

## 1. 六条数据流向

每条都要交代：触发动作、经过哪些组件、写入或读取哪个存储、失败时的分支。

### 路径 1 登录

- **触发**：`POST /login`，提交昵称
- **经过**：视图层校验长度 → `realtime.occupy_nickname`（`SADD chat:nick:occupied`）→ `persist.create_account`（`INSERT account`）→ `realtime.issue_token`（`SET chat:token:<token> EX 1800`）→ `realtime.mark_online`（`SADD chat:online` + `HSET chat:active`）→ `persist.audit` 写审计
- **存储**：Redis 写 3 个 key，MySQL 写 2 张表
- **昵称如何判定重复**：`SADD` 返回 0 即视为已占用；此时再查 `account` 表确认——若表里没有（Redis 脏数据），清掉占位后重抢一次；若表里有，直接拒绝
- **两库分工**：Redis 负责"快"，MySQL 的 `uk_nickname` 负责"准"
- **令牌**：32 字节随机串，存 Redis 并带 1800 秒过期；Cookie 只存令牌本身（`HttpOnly`，JS 读不到）
- **失败分支**：MySQL 插入失败（唯一键冲突）→ `SREM` 回滚占位，返回 409，避免昵称被永久锁死

### 路径 2 发送消息

- **触发**：`POST /send`
- **顺序**：① 内容非空与长度校验（≤500 字）→ ② 限流 `SET chat:flood:<昵称>:<内容摘要> NX EX 120` → ③ `INCR chat:seq` 取序号 → ④ `LPUSH chat:hot` + `LTRIM 0 199` + `RPUSH chat:pending`（一个 pipeline）→ ⑤ `HSET chat:active` 刷新活跃时间
- **何时返回成功**：第 ④ 步 pipeline 执行完立即返回，**此时 MySQL 还没有这条数据**
- **归档时机**：`archiver` 线程 `BRPOP chat:pending`，攒批后 `INSERT IGNORE` 写 `message`
- **失败分支**：限流命中返回 429 并带上剩余秒数；归档失败则把消息原样 `RPUSH` 回队列重试

### 路径 3 读热消息

- **触发**：`GET /chat`
- **存储**：`LRANGE chat:hot 0 19` 取 20 条，反转后渲染
- **为空时回源**：查 `message` 表最近 200 条，`rebuild_hot` 回填后再取 20 条显示。
  只回填 200 条，**绝不把全量历史灌回内存**（这是 Cache-Aside 的边界）

### 路径 4 读历史消息

- **触发**：`GET /history?before=<seq>`
- **存储**：只走 MySQL，`WHERE seq < ? ORDER BY seq DESC LIMIT 20`
- **分页方式**：按 `seq` 游标翻页，不用 `OFFSET`，避免深翻页时扫描前 N 条
- **为什么不走缓存**：历史消息访问频次低、数据量大，进缓存只会挤掉热数据，命中率极低

### 路径 5 在线用户与登出

- **存储**：`chat:online`（Set）存成员，`chat:active`（Hash）存昵称→最近活跃毫秒时间戳
- **超时判定**：`janitor` 线程每 30 秒扫描一次，超过 600 秒没有活跃记录的成员从两个结构中移除，并补一条 `logout` 审计（IP 记为 `timeout`）
- **登出清理**：`SREM chat:online`、`HDEL chat:active`、`DEL chat:token:<token>`、写 `audit_log`、清 Cookie

### 路径 6 故障分支

| 故障 | 现象 | 降级 / 恢复 |
|---|---|---|
| 清空 Redis | 所有人被踢回登录页；热消息为空；在线人数归零 | 运行 `scripts/rebuild_redis.py`：昵称集合、最近 200 条热消息、序号计数器全部从 MySQL 重建，对账差异为 0 |
| MySQL 不可用 | 登录失败（无法落库），`/history` 返回 503 并提示"历史消息暂不可用" | 热窗口仍可读可写，聊天不中断；MySQL 恢复后归档线程自动重连并追平队列积压 |
| 归档线程停摆 | `chat:pending` 持续增长 | 队列不丢数据，线程恢复后批量补写；重复投递被 `uk_idem_key` 丢弃 |
| 发送后进程被杀 | 队列里未消费的消息丢失 | 丢失窗口 = 最后一次归档到进程被杀之间的消息，实测 P95 归档时延 2ms，因此窗口极小 |

## 2. MySQL 表清单

| 表 | 关键字段 | 约束 | 作用 |
|---|---|---|---|
| `account` | nickname, status, created_at, last_login_at | **uk_nickname 唯一** | 昵称唯一性的最终裁决 |
| `message` | idem_key, nickname, seq, content, sent_at, created_at | **uk_idem_key 唯一**、idx_sent_at、idx_nickname_seq、idx_seq | 历史消息权威源，幂等归档 |
| `audit_log` | nickname, action, ip, created_at | idx_nickname_time | 登录登出留痕 |

## 3. Redis key 清单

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

## 4. 缓存与关联方式

1. **读用旁路缓存**：先读 Redis，未命中或为空才回源 MySQL，且回填只写最近 200 条。
2. **写用写后异步落库**：请求只写 Redis，归档批量落 MySQL。
   收益：发送接口 P95 28ms，不随 MySQL 压力波动；
   代价：最多丢一个归档周期（实测 P95 2ms）内的消息，这个窗口在报告里已量化。
3. **关联方式**：两库用昵称做逻辑关联，**不建外键、不做跨库 JOIN**；
   `message` 表冗余存昵称，读历史时不需要关联 `account`。
4. **幂等**：消息的幂等键（UUID）在 Redis 消息体与 MySQL 唯一索引中共用同一个值，
   重复归档必然被丢弃。

## 5. 一致性与恢复

| 场景 | 处理 | 验收判据 | 实测结果 |
|---|---|---|---|
| Redis 被清空 | `scripts/rebuild_redis.py` 重建昵称集合、最近 200 条、序号计数器 | 对账差异为 0 | 47 个昵称 / 200 条消息 / seq=2075，差异 0 |
| 归档中断 | 失败即回灌队列 + 唯一索引兜底 | 重启后总条数与发送数一致 | 1010 发送 / 1010 归档 |
| 发送后进程被杀 | 报告量化丢失窗口 | 给出丢失条数与时间窗 | P95 2ms，最长 4ms |
| MySQL 不可用 | `/history` 降级提示，热窗口照常 | 现场演示降级提示 | 见路径 6 |
