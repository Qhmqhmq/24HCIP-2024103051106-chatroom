# 24大数据1班-2024xxxxxx-张三-chatroom

> 仓库命名格式：`班级-学号-姓名-项目名`，请改成你自己的信息后删除本行。

## 项目简介

50 人以内的内部聊天室。用户输入昵称即可进入，页面显示最近消息与在线人数；
同一昵称 120 秒内不能重复发送相同内容；内存热窗口控制在 200 条以内，更早的消息仍可翻查；
服务或缓存重启后历史消息不丢失。

## 架构类型

分层单体（Layered Monolith）+ 旁路缓存（Cache-Aside）+ 热冷分层存储（Hot-Cold Tiering）。

- 架构图与分层职责：[docs/architecture.md](docs/architecture.md)
- 六条数据流向、表与 key 清单、一致性策略：[docs/data-architecture.md](docs/data-architecture.md)
- 测试结果与截图：[docs/test-results.md](docs/test-results.md)

## 目录结构

```
chatroom/
├─ src/
│  ├─ app.py          路由与编排（视图层与存储层的隔离带）
│  ├─ realtime.py     实时服务层：只碰 Redis
│  ├─ persist.py      持久服务层：只碰 MySQL
│  ├─ archiver.py     归档机制：写后异步落库
│  ├─ db.py           连接工厂
│  └─ config.py       集中配置
├─ templates/         登录页、聊天室页（不含任何存储调用）
├─ static/style.css
├─ sql/01_schema.sql  建库建表
├─ scripts/           并发/性能/重建/截图/造数据脚本
├─ docs/              架构文档、测试结果、截图、命令证据
└─ requirements.txt
```

## 运行步骤

```bash
# 1. 启动数据库：MongoDB 与本项目无关；需要 MySQL 3306 与 Redis 6379
#    Redis: redis-server.exe C:\redis\redis-6379.conf

# 2. 建库建表
mysql -uroot -p < sql/01_schema.sql

# 3. 虚拟环境与依赖
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt

# 4. 配置环境变量（.env 已被 .gitignore 忽略，不会进仓库）
copy .env.example .env
#    填入真实的 MYSQL_PASSWORD

# 5. 运行
python src/app.py
# 打开 http://127.0.0.1:5000
```

## 验证脚本

```bash
python scripts/concurrency_test.py     # N1 10 线程 × 10 轮
python scripts/latency_test.py         # N2 响应时间 / N3 落地时延 / F7 窗口容量
python scripts/rebuild_redis.py        # N4 清空 Redis 后重建与对账
python scripts/seed_demo.py            # 造 30 条演示对话
python scripts/capture_screenshots.py  # 重新生成 docs/screenshots
```

## 验收对照表

| 编号 | 需求 | 状态 | 证据 |
|---|---|---|---|
| F1 | 昵称登录，1-32 字符，重复拒绝 | 完成 | 并发 10 次仅 1 次成功，账号表 1 行（`docs/evidence/n1_concurrency.txt`） |
| F2 | 会话保持，30 分钟无操作重登 | 完成 | 令牌 TTL 1800s 滑动续期，删 Cookie 后跳回登录页 |
| F3 | 首屏显示最近 20 条 | 完成 | `docs/screenshots/02_chat_first_screen.png` |
| F4 | 单条 ≤500 字，同内容 120 秒内拒绝并提示秒数 | 完成 | `docs/screenshots/03_duplicate_rejected.png` |
| F5 | 在线人数与昵称列表，登出消失，10 分钟无活动离线 | 完成 | 右侧在线列表；巡检线程每 30s 清理超时成员 |
| F6 | 历史翻页每页 20 条，到最早有提示 | 完成 | 连翻 52 页共 1055 条，重复 0，`docs/screenshots/04_history_pagination.png` |
| F7 | 热窗口不超过 200 条 | 完成 | 实测稳定 200 条（`docs/evidence/n2n3_perf.txt`） |
| N1 | 并发下昵称唯一、限流准确 | 完成 | 10 线程 × 10 轮，20/20 PASS |
| N2 | 发送 P95 ≤ 100ms 且不随历史量增长 | 完成 | P95 28.7ms，后 100 条比前 100 条还快 7.6ms |
| N3 | 落地时延 ≤ 3s | 完成 | P95 2ms，最大 4ms |
| N4 | 清空 Redis 可重建，对账差异 0 | 完成 | 47 昵称 / 200 条 / seq 2075，差异 0 |
| D1 | GitHub 仓库，README + .gitignore + ≥6 次提交 | 本地完成，待推送 | 本地 7 次提交（`git log --oneline`） |
| D2 | 建库建表脚本可直接执行 | 完成 | `sql/01_schema.sql` |
| D3 | 架构图、六条流向、表与 key 清单、一致性策略 | 完成 | `docs/architecture.md`、`docs/data-architecture.md` |
| D4 | Trae 过程证据 | 待补 | 需在 Trae 内置终端与源代码管理面板自行截图 |

## Trae 使用说明

（此处记录：用 Builder 智能体生成骨架的对话、让 CUE 补全的代码段、
把报错贴给 AI 分析的截图、源代码管理面板的提交记录）

## 敏感信息处理

- 真实口令只存在于本地 `.env`，`.env` 已在 `.gitignore` 中
- 仓库内只保留 `.env.example` 占位
- 若曾误提交，补救措施：`git rm --cached .env` 后重写历史并强制推送，同时更换数据库口令
