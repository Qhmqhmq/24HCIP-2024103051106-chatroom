"""N4 可恢复性验证：清空 Redis 后用脚本重建，并对账到差异为 0

报告里要回答的三个问题，这个脚本全都用数据说话：
  1) 哪些数据能从 MySQL 重建（昵称集合、最近 200 条热消息、序号计数器）
  2) 哪些不能（会话令牌、在线状态、活跃时间——属易失状态，登录后重新生成）
  3) 重建后与 MySQL 的差异是否为 0

用法：python scripts/rebuild_redis.py
"""
import os
import sys

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(BASE_DIR, "src"))

import config      # noqa: E402
import db          # noqa: E402
import persist     # noqa: E402
import realtime    # noqa: E402

PREFIX = "chat:"


def flush_chat_keys(r):
    """模拟 Redis 被清空：只删 chat: 前缀的键，用 scan 不阻塞。"""
    removed = 0
    for key in r.scan_iter(match=PREFIX + "*", count=500):
        removed += r.delete(key)
    return removed


def rebuild(r, conn):
    nicknames = persist.all_nicknames(conn)
    if nicknames:
        r.sadd(realtime.KEY_NICK, *nicknames)

    rows = persist.recent_messages(conn, config.HOT_WINDOW)   # 新 -> 旧
    realtime.rebuild_hot(r, rows)

    seq = persist.max_seq(conn)
    if seq:
        r.set(realtime.KEY_SEQ, seq)

    return len(nicknames), len(rows), seq


def reconcile(r, conn):
    """返回 (差异清单, 是否一致)。"""
    diffs = []

    # 1) 昵称集合
    redis_nicks = set(r.smembers(realtime.KEY_NICK))
    mysql_nicks = set(persist.all_nicknames(conn))
    missing = mysql_nicks - redis_nicks
    extra = redis_nicks - mysql_nicks
    if missing:
        diffs.append(f"昵称缺失 {len(missing)} 个：{sorted(missing)[:5]}")
    if extra:
        diffs.append(f"昵称多余 {len(extra)} 个：{sorted(extra)[:5]}")

    # 2) 热窗口 vs MySQL 最近 200 条
    hot = realtime.hot_messages(r, config.HOT_WINDOW)
    rows = persist.recent_messages(conn, config.HOT_WINDOW)
    redis_seq = [(m["seq"], m["idem"], m["content"]) for m in hot]
    mysql_seq = [(int(row["seq"]), row["idem_key"], row["content"]) for row in rows]
    if redis_seq != mysql_seq:
        only_redis = [x for x in redis_seq if x not in mysql_seq]
        only_mysql = [x for x in mysql_seq if x not in redis_seq]
        diffs.append(f"热窗口不一致：Redis 独有 {len(only_redis)} 条，"
                     f"MySQL 独有 {len(only_mysql)} 条")

    # 3) 序号计数器
    redis_seq_counter = int(r.get(realtime.KEY_SEQ) or 0)
    mysql_max_seq = persist.max_seq(conn)
    if redis_seq_counter != mysql_max_seq:
        diffs.append(f"序号计数器不一致：Redis={redis_seq_counter} MySQL={mysql_max_seq}")

    return diffs, not diffs


def main():
    r = db.redis_conn()
    conn = db.mysql_conn()

    print("=" * 68)
    print("N4 清空 Redis 后重建 + 对账")
    print("=" * 68)

    accounts = persist.count_accounts(conn)
    messages = persist.count_messages(conn)
    pending = r.llen(realtime.KEY_PENDING)
    print(f"重建前：账号 {accounts} 行，消息 {messages} 条，待归档队列 {pending} 条")
    if pending:
        print("  注意：队列里还有未落库的消息，清空会丢失这段窗口（报告需量化）")

    removed = flush_chat_keys(r)
    print(f"已清空 {removed} 个 chat: 键")
    print(f"  校验清空结果：昵称集合={r.scard(realtime.KEY_NICK)}，"
          f"热窗口={realtime.hot_len(r)}，令牌是否失效（下次访问需重新登录）")

    n_nick, n_msg, seq = rebuild(r, conn)
    print()
    print(f"重建完成：昵称 {n_nick} 个，热消息 {n_msg} 条，序号计数器恢复到 {seq}")

    diffs, ok = reconcile(r, conn)
    print()
    print("-" * 68)
    if ok:
        print("对账结果：差异为 0  —— PASS")
    else:
        print("对账结果：发现差异 —— FAIL")
        for d in diffs:
            print("  -", d)
    print("-" * 68)

    print()
    print("重建后 Redis 状态：")
    print(f"  chat:nick:occupied = {r.scard(realtime.KEY_NICK)} 个成员")
    print(f"  chat:hot           = {realtime.hot_len(r)} 条")
    print(f"  chat:seq           = {r.get(realtime.KEY_SEQ)}")
    print("  chat:online / chat:active / chat:token:* 不重建（易失状态，重新登录生成）")

    conn.close()


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
