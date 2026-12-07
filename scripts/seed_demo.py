"""造一批演示对话，用于人工验收与截图。

造 30 条（3 个用户），这样首屏只能显示最后 20 条，正好验证 F3；
再点两次「加载更早的消息」就能验证 F6 的翻页不重不漏。

用法：python scripts/seed_demo.py
"""
import os
import sys
import time

import requests

BASE = "http://127.0.0.1:5000"

# 按发生顺序排列：(昵称, 内容)
SCRIPT = [
    ("张三", "早，今天先把登录和在线状态跑通"),
    ("李四", "我这边 Redis 已经起来了，6379 正常"),
    ("王五", "MySQL 三张表建好了，唯一索引都加上了"),
    ("张三", "昵称去重我用的是 SADD 的返回值"),
    ("李四", "为什么不用 SISMEMBER 先查一下"),
    ("张三", "并发下会两个都读到 0，然后都写进去"),
    ("王五", "所以判断和写入必须在一条命令里完成"),
    ("李四", "懂了，SADD 返回 1 才是抢到了"),
    ("张三", "消息先进 Redis 热窗口，再异步落库"),
    ("王五", "热窗口只保留 200 条，多了就 LTRIM"),
    ("李四", "更早的走 MySQL 分页，不灌回内存"),
    ("张三", "限流是 120 秒内相同内容直接拒"),
    ("王五", "key 里带内容摘要，不同内容不互相影响"),
    ("李四", "在线状态放 Set，活跃时间放 Hash"),
    ("张三", "10 分钟没活动就判离线，线程定时清"),
    ("王五", "清 Redis 之后要能重建，这个必须做"),
    ("李四", "重建脚本我写好了，昵称和最近 200 条"),
    ("张三", "对账结果差异要是 0 才算过"),
    ("王五", "刚跑完，差异 0"),
    ("李四", "并发测试呢，10 线程 10 轮那个"),
    ("张三", "昵称唯一和限流都过了，20 轮全 PASS"),
    ("王五", "压测 1000 条，P95 28 毫秒"),
    ("李四", "落地时延 P95 才 2 毫秒，异步归档挺快"),
    ("张三", "记得把截图存到 docs 里"),
    ("王五", "README 的验收对照表我来填"),
    ("李四", "架构图我画了分层那一版"),
    ("张三", "六条数据流向别忘了写失败分支"),
    ("王五", "Redis 清空、MySQL 停掉都要有降级说明"),
    ("李四", "提交前 git status 看一下，.env 不能进去"),
    ("张三", "好，那我先提一版 feat: 登录与在线状态"),
]


def main():
    sessions = {}
    for nickname in {n for n, _ in SCRIPT}:
        s = requests.Session()
        resp = s.post(f"{BASE}/login", data={"nickname": nickname},
                      allow_redirects=False, timeout=10)
        if resp.status_code == 409:
            print(f"昵称 {nickname} 已存在，跳过该用户的登录（历史数据保留）")
            continue
        sessions[nickname] = s
        print(f"登录成功：{nickname}")

    sent = 0
    for nickname, content in SCRIPT:
        s = sessions.get(nickname)
        if not s:
            continue
        resp = s.post(f"{BASE}/send", json={"content": content}, timeout=10)
        if resp.status_code == 200:
            sent += 1
        else:
            print(f"  发送失败：{nickname} / {content} -> {resp.status_code}")
        time.sleep(0.05)

    print(f"\n共发送 {sent} 条演示消息")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
