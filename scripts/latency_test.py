"""N2 / N3 / F7 验证

N2 发送接口响应时间：累计 1000 条后复测，P95 不超过 100ms 且不随历史量增长
N3 落地时延：消息从发送到出现在 MySQL 不超过 3 秒
F7 容量控制：热窗口长度不超过 200 条

用法：python scripts/latency_test.py
"""
import os
import statistics
import sys
import time

import requests

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(BASE_DIR, "src"))

import db          # noqa: E402
import realtime    # noqa: E402

BASE = "http://127.0.0.1:5000"
TOTAL = 1000
NICK = "性能测试员" + time.strftime("%m%d%H%M")   # 每次运行换昵称，脚本可重复执行


def pct(values, q):
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, int(round((q / 100.0) * (len(ordered) - 1))))
    return ordered[idx]


def main():
    session = requests.Session()
    resp = session.post(f"{BASE}/login", data={"nickname": NICK}, allow_redirects=False, timeout=10)
    if resp.status_code not in (302, 409):
        print("登录失败，无法继续", resp.status_code)
        return
    print(f"账号：{NICK}（若已存在则复用登录态）")

    for i in range(10):                                    # 预热，排除首包抖动
        session.post(f"{BASE}/send", json={"content": f"预热消息 {i} {time.time()}"}, timeout=5)

    latencies = []
    rejected = 0
    started = time.time()

    for i in range(1, TOTAL + 1):
        content = f"压测消息 第{i}条 {time.time_ns()}"
        t0 = time.perf_counter()
        r = session.post(f"{BASE}/send", json={"content": content}, timeout=10)
        latencies.append((time.perf_counter() - t0) * 1000)
        if r.status_code != 200:
            rejected += 1

    elapsed = time.time() - started

    first100 = latencies[:100]
    last100 = latencies[-100:]
    all_ms = latencies

    print()
    print("=" * 68)
    print(f"N2 发送接口响应时间（共 {TOTAL} 条，耗时 {elapsed:.1f}s，非 200 响应 {rejected} 条）")
    print("=" * 68)
    print(f"  全程     P50={statistics.median(all_ms):6.1f}ms  P95={pct(all_ms, 95):6.1f}ms  "
          f"最大={max(all_ms):6.1f}ms")
    print(f"  前 100 条 P50={statistics.median(first100):6.1f}ms  P95={pct(first100, 95):6.1f}ms")
    print(f"  后 100 条 P50={statistics.median(last100):6.1f}ms  P95={pct(last100, 95):6.1f}ms")
    growth = pct(last100, 95) - pct(first100, 95)
    n2_ok = pct(all_ms, 95) <= 100 and abs(growth) < 50
    print(f"  P95 判定（≤100ms）：{'PASS' if pct(all_ms, 95) <= 100 else 'FAIL'}")
    print(f"  随历史量增长（后100 - 前100）：{growth:+.1f}ms → "
          f"{'基本不变 PASS' if abs(growth) < 50 else '明显变慢 FAIL'}")

    # ---------------- 等归档追平 ----------------
    conn = db.mysql_conn()
    r = db.redis_conn()
    expected = TOTAL + 10
    deadline = time.time() + 10
    while time.time() < deadline:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS c FROM message WHERE nickname = %s", (NICK,))
            archived = cur.fetchone()["c"]
        if archived >= expected:
            break
        time.sleep(0.2)

    with conn.cursor() as cur:
        cur.execute(
            "SELECT COUNT(*) AS c, "
            "  MAX(TIMESTAMPDIFF(MICROSECOND, sent_at, created_at)) / 1000 AS max_ms "
            "FROM message WHERE nickname = %s", (NICK,))
        stats = cur.fetchone()

        cur.execute(
            "SELECT TIMESTAMPDIFF(MICROSECOND, sent_at, created_at) / 1000 AS d "
            "FROM message WHERE nickname = %s ORDER BY d", (NICK,))
        delays = [float(row["d"]) for row in cur.fetchall()]

    print()
    print("=" * 68)
    print("N3 落地时延（发送时间 -> MySQL 归档时间）")
    print("=" * 68)
    print(f"  已归档 {stats['c']} 条 / 发送 {expected} 条")
    if delays:
        print(f"  P50={statistics.median(delays):.0f}ms  P95={pct(delays, 95):.0f}ms  "
              f"最大={max(delays):.0f}ms")
    n3_ok = stats["c"] >= expected and (not delays or pct(delays, 95) <= 3000)
    print(f"  P95 ≤ 3000ms：{'PASS' if n3_ok else 'FAIL'}")

    hot = realtime.hot_len(r)
    print()
    print("=" * 68)
    print("F7 容量控制")
    print("=" * 68)
    print(f"  热窗口当前长度 = {hot}（上限 200）")
    f7_ok = hot <= 200
    print(f"  判定：{'PASS' if f7_ok else 'FAIL'}")

    print()
    print("-" * 68)
    print("N2:", "PASS" if n2_ok else "FAIL",
          "| N3:", "PASS" if n3_ok else "FAIL",
          "| F7:", "PASS" if f7_ok else "FAIL")
    print("-" * 68)
    conn.close()


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
