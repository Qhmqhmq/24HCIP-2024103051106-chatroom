"""归档机制：把 Redis 的 chat:pending 批量、幂等地写入 MySQL。

单独线程跑，不阻塞请求。Redis 里先进队列、再由它慢慢落库，这就是「写后异步落库」。
"""
import json
import threading
import time

import config
import db
import persist
import realtime


class Archiver(threading.Thread):
    def __init__(self, r=None):
        super().__init__(name="archiver", daemon=True)
        self.r = r or db.redis_conn()
        self.stopping = threading.Event()
        self.conn = None
        self.stats = {"batches": 0, "inserted": 0, "duplicated": 0, "errors": 0}

    def _conn(self):
        """连接断了就重连，避免 MySQL 重启后线程空转。"""
        if self.conn is None:
            self.conn = db.mysql_conn()
        else:
            try:
                self.conn.ping(reconnect=True)
            except Exception:
                self.conn = db.mysql_conn()
        return self.conn

    def run(self):
        while not self.stopping.is_set():
            try:
                item = self.r.brpop(realtime.KEY_PENDING, timeout=1)
            except Exception:
                time.sleep(0.5)
                continue
            if not item:
                continue

            batch = [json.loads(item[1])]
            # 队列里有就顺手多取一些，减少往返
            while len(batch) < config.ARCHIVE_BATCH and not self.stopping.is_set():
                raw = self.r.rpop(realtime.KEY_PENDING)
                if not raw:
                    break
                batch.append(json.loads(raw))
            # brpop / rpop 都从队尾取，batch 内是「新 -> 旧」；
            # 反转后按发送顺序落库，保证 MySQL 中 seq 递增与真实顺序一致
            self._flush(list(reversed(batch)))

    def _flush(self, batch):
        try:
            inserted = persist.archive_batch(self._conn(), batch) or 0
            self.stats["batches"] += 1
            self.stats["inserted"] += inserted
            self.stats["duplicated"] += len(batch) - inserted
        except Exception:
            self.stats["errors"] += 1
            # 落库失败就原样塞回队列，等下一轮重试；重复投递由唯一索引兜底
            try:
                pipe = self.r.pipeline(transaction=False)
                for msg in batch:
                    pipe.rpush(realtime.KEY_PENDING, json.dumps(msg, ensure_ascii=False))
                pipe.execute()
            except Exception:
                pass
            time.sleep(1)

    def stop(self):
        self.stopping.set()
