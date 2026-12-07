"""持久服务层：只碰 MySQL，负责账号、归档、审计、历史分页。

这一层不参与毫秒级限流判定，也不读 Redis。
"""
from datetime import datetime

import pymysql

import config


def _ts(ms):
    return datetime.fromtimestamp(ms / 1000.0)


# ------------------------- 账号（F1 的最终裁决）-------------------------
def create_account(conn, nickname, ip=None):
    """插入账号。返回 True 成功，False 表示昵称已存在（唯一索引挡住）。

    唯一性最终由 uk_nickname 决定：Redis 集合只是加速层，清了也能从这张表重建。
    """
    sql = ("INSERT INTO account (nickname, status, created_at, last_login_at) "
           "VALUES (%s, 1, NOW(), NOW())")
    try:
        with conn.cursor() as cur:
            cur.execute(sql, (nickname,))
        return True
    except pymysql.err.IntegrityError:
        return False


def account_exists(conn, nickname):
    with conn.cursor() as cur:
        cur.execute("SELECT 1 FROM account WHERE nickname = %s LIMIT 1", (nickname,))
        return cur.fetchone() is not None


def touch_login(conn, nickname):
    with conn.cursor() as cur:
        cur.execute("UPDATE account SET last_login_at = NOW() WHERE nickname = %s", (nickname,))


def all_nicknames(conn):
    with conn.cursor() as cur:
        cur.execute("SELECT nickname FROM account")
        return [row["nickname"] for row in cur.fetchall()]


# ------------------------- 归档（写后异步落库）-------------------------
def archive_batch(conn, messages):
    """幂等批量写入。重复的幂等键会被 uk_idem_key 丢弃，不报错。

    返回真正插入的行数；重复投递时返回 0，这就是「幂等」的验收依据。
    """
    if not messages:
        return 0
    sql = ("INSERT IGNORE INTO message (idem_key, nickname, seq, content, sent_at) "
           "VALUES (%s, %s, %s, %s, %s)")
    rows = [(m["idem"], m["nick"], m["seq"], m["content"], _ts(m["sent_at"]))
            for m in messages]
    with conn.cursor() as cur:
        return cur.executemany(sql, rows)


# ------------------------- 历史分页（F6）-------------------------
def fetch_history(conn, before_seq=None, limit=None):
    """按 seq 游标向前翻，返回新 -> 旧。不走缓存，直接查 MySQL。"""
    limit = limit or config.PAGE_SIZE
    with conn.cursor() as cur:
        if before_seq:
            cur.execute("SELECT idem_key, nickname, seq, content, sent_at FROM message "
                        "WHERE seq < %s ORDER BY seq DESC LIMIT %s", (before_seq, limit))
        else:
            cur.execute("SELECT idem_key, nickname, seq, content, sent_at FROM message "
                        "ORDER BY seq DESC LIMIT %s", (limit,))
        return cur.fetchall()


def recent_messages(conn, limit=None):
    """重建热窗口用：最近 limit 条，新 -> 旧。"""
    return fetch_history(conn, None, limit or config.HOT_WINDOW)


def max_seq(conn):
    with conn.cursor() as cur:
        cur.execute("SELECT COALESCE(MAX(seq), 0) AS s FROM message")
        # MySQL 的 COALESCE 可能返回 Decimal，Redis 不接受，统一转成 int
        return int(cur.fetchone()["s"] or 0)


def count_messages(conn):
    with conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) AS c FROM message")
        return cur.fetchone()["c"]


def count_accounts(conn):
    with conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) AS c FROM account")
        return cur.fetchone()["c"]


# ------------------------- 审计 --------------------------
def audit(conn, nickname, action, ip="127.0.0.1"):
    sql = "INSERT INTO audit_log (nickname, action, ip) VALUES (%s, %s, %s)"
    with conn.cursor() as cur:
        cur.execute(sql, (nickname, action, ip))
