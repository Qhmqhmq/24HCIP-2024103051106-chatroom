"""集中配置：所有可调参数与连接信息只在这里出现一次。"""
import os

import pymysql
from dotenv import load_dotenv, find_dotenv

load_dotenv(find_dotenv())

# ---------------- 连接信息 ----------------
MYSQL_CONF = {
    "host": os.getenv("MYSQL_HOST", "127.0.0.1"),
    "port": int(os.getenv("MYSQL_PORT", "3306")),
    "user": os.getenv("MYSQL_USER", "root"),
    "password": os.getenv("MYSQL_PASSWORD", ""),
    "database": os.getenv("MYSQL_DB", "chatroom"),
    "charset": "utf8mb4",
    "cursorclass": pymysql.cursors.DictCursor,
    "autocommit": True,
    "connect_timeout": 3,
}

REDIS_CONF = {
    "host": os.getenv("REDIS_HOST", "127.0.0.1"),
    "port": int(os.getenv("REDIS_PORT", "6379")),
    "db": int(os.getenv("REDIS_DB", "0")),
    "password": os.getenv("REDIS_PASSWORD") or None,
    "decode_responses": True,
    "socket_timeout": 3,
}

# ---------------- 业务参数 ----------------
HOT_WINDOW = 200          # 热消息窗口长度上限（F7）
PAGE_SIZE = 20            # 首屏条数与历史分页大小（F3 / F6）
TOKEN_TTL = 1800          # 会话令牌 30 分钟无操作失效（F2）
FLOOD_WINDOW = 120        # 同昵称重复内容的拦截窗口（F4）
MAX_CONTENT = 500         # 单条消息最大字数（F4）
MAX_NICK = 32             # 昵称长度上限（F1）
OFFLINE_TIMEOUT = 600     # 10 分钟无活动视为离线（F5）
ARCHIVE_BATCH = 100       # 归档批大小

SECRET_KEY = os.getenv("SECRET_KEY", "dev-only-secret")
