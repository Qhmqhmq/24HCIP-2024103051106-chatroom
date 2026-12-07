"""N1 并发正确性验证：10 线程 × 10 轮

两件事各测 10 轮，每轮 10 个线程同时起跑：
  1) 同一昵称并发登录，只允许 1 次成功，且账号表只有 1 行
  2) 同一昵称并发发送相同内容，只允许 1 次被接受，其余返回 429

用法：python scripts/concurrency_test.py
"""
import os
import sys
import threading
import time

import requests

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(BASE_DIR, "src"))

import db          # noqa: E402

BASE = "http://127.0.0.1:5000"
ROUNDS = 10
THREADS = 10
RUN = time.strftime("%m%d%H%M")      # 每次运行用不同昵称前缀，脚本可重复执行


def try_login(nickname, barrier, results, index):
    session = requests.Session()
    barrier.wait()
    try:
        resp = session.post(f"{BASE}/login", data={"nickname": nickname},
                            allow_redirects=False, timeout=10)
        results[index] = resp.status_code
    except Exception as exc:                                    # noqa: BLE001
        results[index] = f"ERR {exc}"


def round_login(round_no):
    nickname = f"并发{RUN}-{round_no:02d}号"
    barrier = threading.Barrier(THREADS)
    results = [None] * THREADS
    threads = [threading.Thread(target=try_login, args=(nickname, barrier, results, i))
               for i in range(THREADS)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    success = results.count(302)
    conflict = results.count(409)
    conn = db.mysql_conn()
    rows = _account_rows(conn, nickname)
    conn.close()
    ok = success == 1 and rows == 1
    print(f"  第 {round_no:2d} 轮  昵称={nickname}  成功={success}  拒绝={conflict}  "
          f"账号表行数={rows}  {'PASS' if ok else 'FAIL'}")
    return ok


def _account_rows(conn, nickname):
    with conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) AS c FROM account WHERE nickname = %s", (nickname,))
        return cur.fetchone()["c"]


def round_flood(round_no):
    """同一昵称并发发相同内容，只应被接受 1 次。"""
    nickname = f"限流{RUN}-{round_no:02d}号"
    session = requests.Session()
    session.post(f"{BASE}/login", data={"nickname": nickname}, allow_redirects=False, timeout=10)

    content = f"这是一条用于并发限流验证的消息 {round_no}"
    barrier = threading.Barrier(THREADS)
    codes = [None] * THREADS

    def send(i):
        barrier.wait()
        try:
            resp = session.post(f"{BASE}/send", json={"content": content}, timeout=10)
            codes[i] = resp.status_code
        except Exception as exc:                                # noqa: BLE001
            codes[i] = f"ERR {exc}"

    threads = [threading.Thread(target=send, args=(i,)) for i in range(THREADS)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    accepted = codes.count(200)
    rejected = codes.count(429)
    ok = accepted == 1 and rejected == THREADS - 1
    print(f"  第 {round_no:2d} 轮  昵称={nickname}  接受={accepted}  限流拒绝={rejected}  "
          f"{'PASS' if ok else 'FAIL'}")
    return ok


def main():
    print("=" * 68)
    print("N1 并发昵称唯一性验证：10 线程同时登录同一昵称，共 10 轮")
    print("=" * 68)
    login_ok = [round_login(i + 1) for i in range(ROUNDS)]

    print()
    print("=" * 68)
    print("N1 并发限流验证：10 线程同时发相同内容，共 10 轮")
    print("=" * 68)
    flood_ok = [round_flood(i + 1) for i in range(ROUNDS)]

    print()
    print("-" * 68)
    print(f"昵称唯一性：{sum(login_ok)}/{ROUNDS} 轮通过")
    print(f"限流准确性：{sum(flood_ok)}/{ROUNDS} 轮通过")
    print("总判定：", "PASS" if all(login_ok) and all(flood_ok) else "FAIL")
    print("-" * 68)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
