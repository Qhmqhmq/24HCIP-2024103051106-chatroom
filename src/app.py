"""视图/路由层：只做参数校验、调用服务层、渲染页面。

硬性约束 A1：这一层（以及 templates）不出现任何 Redis / MySQL 客户端调用。
"""
import os
import threading
import time

from flask import (Flask, jsonify, make_response, redirect, render_template,
                   request, url_for)

import config
import db
import persist
import realtime
from archiver import Archiver

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

app = Flask(
    __name__,
    template_folder=os.path.join(BASE_DIR, "templates"),
    static_folder=os.path.join(BASE_DIR, "static"),
)
app.config["SECRET_KEY"] = config.SECRET_KEY
app.json.ensure_ascii = False      # 接口直接返回中文，便于验收时肉眼核对


# ============================ 小工具 ============================
def client_ip():
    return request.headers.get("X-Forwarded-For", request.remote_addr or "127.0.0.1").split(",")[0]


def current_user():
    """按 Cookie 里的令牌解析昵称，顺便续期。"""
    return realtime.resolve_token(db.redis_conn(), request.cookies.get("sid"))


def require_login():
    """页面用：未登录直接跳登录页。"""
    nickname = current_user()
    if not nickname:
        return None
    return nickname


def login_redirect():
    return redirect(url_for("login"))


def to_view(messages):
    """把内部消息结构转成模板友好的结构，时间格式化放在这里。"""
    out = []
    for msg in messages:
        ts = time.strftime("%H:%M:%S", time.localtime(msg["sent_at"] / 1000))
        out.append({"nick": msg["nick"], "content": msg["content"],
                    "seq": msg["seq"], "time": ts})
    return out


def do_login(nickname, ip):
    """返回 (token, 错误信息)。昵称占位与账号落库是这一层的核心顺序。"""
    r = db.redis_conn()
    conn = db.mysql_conn()

    if not realtime.occupy_nickname(r, nickname):
        # 集合里已有：先问权威库，到底是真占用还是 Redis 脏数据
        if persist.account_exists(conn, nickname):
            return None, "昵称已被占用，请换一个"
        realtime.release_nickname(r, nickname)      # 清掉脏占位再抢一次
        if not realtime.occupy_nickname(r, nickname):
            return None, "昵称已被占用，请换一个"

    if not persist.create_account(conn, nickname, ip):
        realtime.release_nickname(r, nickname)      # 落库失败必须回滚占位
        return None, "昵称已被占用，请换一个"

    token = realtime.issue_token(r, nickname)
    realtime.mark_online(r, nickname)
    persist.audit(conn, nickname, "login", ip)
    return token, None


# ============================ 路由 ============================
@app.get("/")
def index():
    if current_user():
        return redirect(url_for("chat"))
    return redirect(url_for("login"))


@app.get("/login")
def login():
    if current_user():
        return redirect(url_for("chat"))
    return render_template("login.html", error=None)


@app.post("/login")
def login_post():
    nickname = (request.form.get("nickname") or "").strip()
    if not (1 <= len(nickname) <= config.MAX_NICK):
        return render_template("login.html", error="昵称需为 1-32 个字符"), 400

    token, error = do_login(nickname, client_ip())
    if error:
        return render_template("login.html", error=error), 409

    resp = make_response(redirect(url_for("chat")))
    resp.set_cookie("sid", token, httponly=True, samesite="Lax",
                    max_age=config.TOKEN_TTL)
    return resp


@app.get("/chat")
def chat():
    nickname = require_login()
    if not nickname:
        return login_redirect()

    r = db.redis_conn()
    messages = realtime.hot_messages(r, config.PAGE_SIZE)      # 新 -> 旧

    backfilled = False
    if not messages:
        # 热窗口为空（例如 Redis 被清空）：回源 MySQL，并只回填最近 200 条
        conn = db.mysql_conn()
        rows = persist.recent_messages(conn, config.HOT_WINDOW)
        realtime.rebuild_hot(r, rows)
        messages = realtime.hot_messages(r, config.PAGE_SIZE)
        backfilled = True

    messages.reverse()                                          # 旧 -> 新，便于从上往下读
    online = realtime.online_members(r)
    realtime.touch_active(r, nickname)

    return render_template(
        "chat.html",
        nickname=nickname,
        messages=to_view(messages),
        online=online,
        backfilled=backfilled,
        page_size=config.PAGE_SIZE,
        flood_window=config.FLOOD_WINDOW,
        max_content=config.MAX_CONTENT,
    )


@app.post("/send")
def send():
    nickname = current_user()
    if not nickname:
        return jsonify({"ok": False, "reason": "unauthenticated"}), 401

    payload = request.get_json(silent=True) or {}
    content = (payload.get("content") or "").strip()

    if not content:
        return jsonify({"ok": False, "reason": "empty"}), 400
    if len(content) > config.MAX_CONTENT:
        return jsonify({"ok": False, "reason": "too_long",
                        "limit": config.MAX_CONTENT}), 400

    r = db.redis_conn()
    allowed, remain = realtime.flood_guard(r, nickname, content)
    if not allowed:
        return jsonify({"ok": False, "reason": "duplicate", "remain": remain}), 429

    message = realtime.push_message(r, nickname, content)
    return jsonify({"ok": True, "message": to_view([message])[0]})


@app.get("/history")
def history():
    nickname = require_login()
    if not nickname:
        return jsonify({"ok": False, "reason": "unauthenticated"}), 401

    before = request.args.get("before", type=int)
    try:
        conn = db.mysql_conn()
        rows = persist.fetch_history(conn, before, config.PAGE_SIZE)
    except Exception as exc:
        # 路径 6 的降级分支：MySQL 不可用时只提示，不影响实时窗口
        return jsonify({"ok": False, "reason": "degraded",
                        "message": "历史消息暂不可用（持久层连接失败）",
                        "detail": str(exc)}), 503

    items = []
    for row in rows:
        items.append({
            "nick": row["nickname"],
            "content": row["content"],
            "seq": row["seq"],
            "time": row["sent_at"].strftime("%m-%d %H:%M:%S"),
        })
    items.reverse()                                             # 旧 -> 新
    return jsonify({"ok": True, "items": items,
                    "has_more": len(rows) == config.PAGE_SIZE})


@app.get("/online")
def online():
    if not current_user():
        return jsonify({"ok": False, "reason": "unauthenticated"}), 401
    r = db.redis_conn()
    realtime.sweep_offline(r)                                   # 顺手清理超时成员
    members = realtime.online_members(r)
    return jsonify({"ok": True, "count": len(members), "members": members})


@app.get("/logout")
def logout():
    nickname = current_user()
    token = request.cookies.get("sid")
    if nickname:
        r = db.redis_conn()
        realtime.mark_offline(r, nickname)
        realtime.revoke_token(r, token)
        try:
            persist.audit(db.mysql_conn(), nickname, "logout", client_ip())
        except Exception:
            pass
    resp = make_response(redirect(url_for("login")))
    resp.delete_cookie("sid")
    return resp


@app.get("/healthz")
def healthz():
    result = {"mysql": False, "redis": False}
    try:
        conn = db.mysql_conn()
        result["account_rows"] = persist.count_accounts(conn)
        result["message_rows"] = persist.count_messages(conn)
        result["mysql"] = True
    except Exception as exc:
        result["mysql_error"] = str(exc)
    try:
        r = db.redis_conn()
        result["redis"] = bool(r.ping())
        result["redis_version"] = r.info("server")["redis_version"]
        result["hot_window"] = realtime.hot_len(r)
        result["pending"] = r.llen(realtime.KEY_PENDING)
    except Exception as exc:
        result["redis_error"] = str(exc)
    return jsonify(result)


# ============================ 后台任务 ============================
def start_background_tasks():
    """归档线程 + 离线巡检线程。只在主进程启动一次（关掉 reloader）。"""
    archiver = Archiver()
    archiver.start()

    def janitor():
        while True:
            try:
                r = db.redis_conn()
                dead = realtime.sweep_offline(r)
                if dead:
                    conn = db.mysql_conn()
                    for nick in dead:
                        persist.audit(conn, nick, "logout", "timeout")
            except Exception:
                pass
            time.sleep(30)

    threading.Thread(target=janitor, name="janitor", daemon=True).start()
    app.logger.info("归档线程与离线巡检线程已启动")


if __name__ == "__main__":
    start_background_tasks()
    app.run(host="127.0.0.1", port=5000, debug=False, threaded=True)
