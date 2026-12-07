"""实时服务层：只碰 Redis，不落库、不做历史分页。

Redis key 清单（统一前缀 chat:，报告里必须登记这一张表）
--------------------------------------------------------------------------
key 语义            数据类型  用途                    过期策略        能否重建
chat:nick:occupied  Set      昵称原子去重             不过期          能，从 account 全量重建
chat:token:<token>  String   登录态校验               1800s 滑动过期   不能，需重新登录
chat:hot            List     最近消息顺序读写          靠 LTRIM 控长    能，从 message 最近 200 条重建
chat:online         Set      在线人数与成员判断        靠定时清理       不能，属易失状态
chat:active         Hash     昵称 -> 最近活跃时间(ms)  靠定时清理       不能，属易失状态
chat:flood:<n>:<h>  String   重复内容判定             120s            不需要
chat:pending        List     待归档队列（写后异步落库） 靠消费          不能，丢了即丢消息
chat:seq            String   全局递增序号（游标分页）   不过期          能，从 message 的 max(seq) 重建
--------------------------------------------------------------------------
"""
import hashlib
import json
import secrets
import time
import uuid

import config

KEY_NICK = "chat:nick:occupied"
KEY_HOT = "chat:hot"
KEY_ONLINE = "chat:online"
KEY_ACTIVE = "chat:active"
KEY_PENDING = "chat:pending"
KEY_SEQ = "chat:seq"
TOKEN_PREFIX = "chat:token:"
FLOOD_PREFIX = "chat:flood:"


def now_ms():
    return int(time.time() * 1000)


# ------------------------- 昵称占位（F1 / A2）-------------------------
def occupy_nickname(r, nickname):
    """SADD 一条命令同时完成「判断 + 写入」，返回 True 表示抢到了。

    绝不能写成 sismember 再 sadd：两个并发请求会同时读到 0 然后都写入。
    """
    return r.sadd(KEY_NICK, nickname) == 1


def release_nickname(r, nickname):
    """占位成功但 MySQL 落库失败时回滚占位，避免昵称被永久占用。"""
    r.srem(KEY_NICK, nickname)


# ------------------------- 会话令牌（F2）-------------------------
def issue_token(r, nickname):
    token = secrets.token_urlsafe(32)
    r.set(TOKEN_PREFIX + token, nickname, ex=config.TOKEN_TTL)
    return token


def resolve_token(r, token):
    """校验令牌并续期：每次访问把 TTL 重置为 30 分钟，实现「30 分钟无操作才失效」。"""
    if not token:
        return None
    key = TOKEN_PREFIX + token
    nickname = r.get(key)
    if nickname:
        r.expire(key, config.TOKEN_TTL)
    return nickname


def revoke_token(r, token):
    if token:
        r.delete(TOKEN_PREFIX + token)


# ------------------------- 刷屏判定（F4 / A2）-------------------------
def flood_guard(r, nickname, content):
    """返回 (是否放行, 剩余秒数)。

    key 里带内容摘要：不同内容互不影响，相同内容才互斥。
    SET NX EX 一条命令完成「判断 + 占位 + 自动过期」，天然原子。
    """
    digest = hashlib.md5(content.encode("utf-8")).hexdigest()[:16]
    key = "%s%s:%s" % (FLOOD_PREFIX, nickname, digest)
    if r.set(key, "1", nx=True, ex=config.FLOOD_WINDOW):
        return True, 0
    remain = r.ttl(key)
    return False, max(1, remain if remain and remain > 0 else config.FLOOD_WINDOW)


# ------------------------- 热消息窗口（F3 / F7）-------------------------
def next_seq(r):
    return r.incr(KEY_SEQ)


def push_message(r, nickname, content):
    """写热窗口 + 进归档队列。请求返回时 MySQL 还没有这条数据（写后异步落库）。"""
    message = {
        "idem": uuid.uuid4().hex,
        "nick": nickname,
        "seq": next_seq(r),
        "content": content,
        "sent_at": now_ms(),
    }
    raw = json.dumps(message, ensure_ascii=False)
    pipe = r.pipeline(transaction=False)
    pipe.lpush(KEY_HOT, raw)
    pipe.ltrim(KEY_HOT, 0, config.HOT_WINDOW - 1)   # 只保留最近 200 条
    pipe.rpush(KEY_PENDING, raw)
    pipe.execute()
    touch_active(r, nickname)
    return message


def hot_messages(r, limit=None):
    """返回最近 limit 条，索引 0 是**最新**一条。"""
    limit = limit or config.PAGE_SIZE
    return [json.loads(x) for x in r.lrange(KEY_HOT, 0, limit - 1)]


def rebuild_hot(r, rows):
    """用 MySQL 的最近 200 条重建热窗口。rows 必须按 seq 倒序（新 -> 旧）。"""
    r.delete(KEY_HOT)
    pipe = r.pipeline(transaction=False)
    for row in rows:
        msg = {
            "idem": row["idem_key"],
            "nick": row["nickname"],
            "seq": int(row["seq"]),
            "content": row["content"],
            "sent_at": int(row["sent_at"].timestamp() * 1000),
        }
        pipe.rpush(KEY_HOT, json.dumps(msg, ensure_ascii=False))
    pipe.execute()


def hot_len(r):
    return r.llen(KEY_HOT)


# ------------------------- 在线状态（F5）-------------------------
def mark_online(r, nickname):
    pipe = r.pipeline(transaction=False)
    pipe.sadd(KEY_ONLINE, nickname)
    pipe.hset(KEY_ACTIVE, nickname, now_ms())
    pipe.execute()


def touch_active(r, nickname):
    r.hset(KEY_ACTIVE, nickname, now_ms())


def mark_offline(r, nickname):
    pipe = r.pipeline(transaction=False)
    pipe.srem(KEY_ONLINE, nickname)
    pipe.hdel(KEY_ACTIVE, nickname)
    pipe.execute()


def online_members(r):
    return sorted(r.smembers(KEY_ONLINE))


def sweep_offline(r, timeout=None):
    """清掉超过 timeout 秒没有活动的成员，返回被清理的昵称列表。

    两类都要清：活跃时间过期的；以及在线集合里有但活跃映射里没有记录的僵尸成员。
    """
    timeout = timeout or config.OFFLINE_TIMEOUT
    now = now_ms()
    active = r.hgetall(KEY_ACTIVE)
    dead = [n for n, ts in active.items() if now - int(ts) > timeout * 1000]
    dead += [n for n in r.smembers(KEY_ONLINE) if n not in active]
    dead = sorted(set(dead))
    if dead:
        pipe = r.pipeline(transaction=False)
        for nick in dead:
            pipe.srem(KEY_ONLINE, nick)
            pipe.hdel(KEY_ACTIVE, nick)
        pipe.execute()
    return dead
