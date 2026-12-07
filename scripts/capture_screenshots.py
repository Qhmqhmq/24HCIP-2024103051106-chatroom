"""用系统 Edge 无头模式抓取验收截图，并把关键判据打印出来作为文字证据。

产出：docs/screenshots/*.png
用法：python scripts/capture_screenshots.py
"""
import os
import sys

from playwright.sync_api import sync_playwright

BASE = "http://127.0.0.1:5000"
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(BASE_DIR, "docs", "screenshots")

DEMO_NICK = "截图演示员"
FLOOD_TEXT = "这条消息用来验证 120 秒内重复内容会被拒绝"


def count_messages(page):
    return page.locator(".msg").count()


def seqs(page):
    return page.eval_on_selector_all(".msg", "els => els.map(e => e.dataset.seq)")


def main():
    os.makedirs(OUT, exist_ok=True)
    stats = []

    with sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge", headless=True)
        ctx = browser.new_context(viewport={"width": 1280, "height": 860},
                                  device_scale_factor=2, locale="zh-CN")
        page = ctx.new_page()

        # ---------- 1 登录页 ----------
        page.goto(f"{BASE}/login", wait_until="networkidle")
        page.screenshot(path=os.path.join(OUT, "01_login.png"))
        print("[1] 登录页已截图")

        # ---------- 2 首屏（F3：最近 20 条）----------
        page.fill("#nickname", DEMO_NICK)
        page.click("button[type=submit]")
        page.wait_for_url("**/chat", timeout=10000)
        page.wait_for_timeout(400)
        first = count_messages(page)
        # 滚到顶部：同时露出「加载更早的消息」按钮和第一条消息，便于数清 20 条
        page.evaluate("document.getElementById('messages').scrollTop = 0")
        page.wait_for_timeout(200)
        page.screenshot(path=os.path.join(OUT, "02_chat_first_screen.png"))
        stats.append(f"F3 首屏消息条数 = {first}（要求 20）")
        print(f"[2] 首屏 {first} 条，已截图")

        # ---------- 3 限流（F4）----------
        page.fill("#input", FLOOD_TEXT)
        page.click("#sendBtn")
        page.wait_for_function("document.querySelectorAll('.msg').length > %d" % first,
                              timeout=8000)
        page.fill("#input", FLOOD_TEXT)
        page.click("#sendBtn")
        page.wait_for_selector(".toast.show", timeout=8000)
        toast_text = page.inner_text(".toast")
        page.screenshot(path=os.path.join(OUT, "03_duplicate_rejected.png"))
        stats.append(f"F4 重复内容提示 = “{toast_text}”")
        print(f"[3] 限流提示：{toast_text}")

        # ---------- 4 历史翻页（F6）----------
        before = set(seqs(page))
        seen = set(before)
        duplicates = 0
        pages = 0
        for _ in range(80):
            btn = page.locator("#loadMore")
            if btn.is_disabled():
                break
            btn.click()
            page.wait_for_timeout(150)
            now = seqs(page)
            if len(now) == len(before):
                break
            new = [s for s in now if s not in before]
            duplicates += len(new) - len(set(new))
            seen.update(new)
            before = set(now)
            pages += 1
        btn_text = page.inner_text("#loadMore")
        page.screenshot(path=os.path.join(OUT, "04_history_pagination.png"))
        stats.append(f"F6 连续翻 {pages} 页，累计 {len(seen)} 条，重复 {duplicates} 条，"
                     f"按钮状态“{btn_text}”")
        print(f"[4] 翻了 {pages} 页，累计 {len(seen)} 条，重复 {duplicates} 条，按钮：{btn_text}")

        # ---------- 5 健康检查 ----------
        page.goto(f"{BASE}/healthz", wait_until="networkidle")
        page.screenshot(path=os.path.join(OUT, "05_healthz.png"))
        print("[5] /healthz 已截图")

        ctx.close()
        browser.close()

    print()
    print("=" * 66)
    for line in stats:
        print(line)
    print("=" * 66)
    print(f"截图目录：{OUT}")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
