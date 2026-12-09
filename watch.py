"""每 N 分鐘檢查清單裡的帳號有沒有新貼文，把網址換成 fixupx 之後丟到 Discord webhook。

設定檔 watch.json（照 watch.example.json 複製一份來改），每一輪都會重新讀，改帳號清單不用重啟。
訊息文字用 message 範本，{author} 換成帳號、{url} 換成連結；預設「**📢 來自 @帳號 的新貼文！ 🔗 [連結](網址)**」（整行粗體），
Discord 會把 [連結](網址) 顯示成可點的「連結」兩個字，網址本身藏起來。
環境變數 DISCORD_WEBHOOK_URL 有設的話，會蓋過設定檔裡的 discord_webhook。

用法（Linux）：
  ./watch.sh                # 一直跑
  ./watch.sh --once         # 只跑一輪（測試，或給 cron 用）
  ./watch.sh --dry-run      # 不送 Discord，只印出要送的內容

- 帳號第一次被檢查時只記下目前的貼文當基準，不會把舊貼文全部貼出來。
- 網址送進 Discord 成功才記為看過；送失敗的下一輪會再送。
- 整輪都抓不到資料，或登入失效（X 個人頁沒登入也看得到，但只有最新 5 則）時，
  在 Discord 發一次警告；恢復時再發一次。
"""
import argparse
import asyncio
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

from playwright.async_api import async_playwright

from scrape import HERE, NotLoggedIn, find_new, load_seen, open_browser, save_seen, save_state, scrape


DEFAULT_MESSAGE = "**📢 來自 @{author} 的新貼文！ 🔗 [連結]({url})**"


def log(msg):
    print(f"{datetime.now():%m-%d %H:%M:%S} {msg}", flush=True)


def load_config(path):
    cfg = json.loads(path.read_text(encoding="utf-8"))
    cfg["users"] = [u.strip().lstrip("@") for u in cfg.get("users", []) if u.strip()]
    cfg["discord_webhook"] = os.environ.get("DISCORD_WEBHOOK_URL") or cfg.get("discord_webhook", "")
    cfg["interval_minutes"] = float(cfg.get("interval_minutes", 10))
    cfg["link_domain"] = cfg.get("link_domain", "fixupx.com")
    cfg["message"] = cfg.get("message") or DEFAULT_MESSAGE
    return cfg


def to_link(row, domain):
    return f"https://{domain}/{row['author'] or 'i'}/status/{row['id']}"


def to_message(row, cfg):
    """套用 message 範本：{author} 換成帳號（底線跳脫，免得被 Discord 當成斜體），{url} 換成連結。"""
    author = (row["author"] or "?").replace("_", "\\_")
    return cfg["message"].replace("{author}", author).replace("{url}", to_link(row, cfg["link_domain"]))


def discord_send(webhook, content, dry_run=False):
    """送一則訊息到 Discord webhook，成功回 True。遇到 429 會照 retry_after 等一下再送。"""
    if dry_run:
        log(f"[dry-run] → Discord：{content}")
        return True
    # allowed_mentions 空的：訊息裡就算出現 @everyone 之類也不會真的通知人
    body = json.dumps({"content": content, "allowed_mentions": {"parse": []}}).encode()
    for _ in range(5):
        req = urllib.request.Request(webhook, data=body, method="POST", headers={
            "Content-Type": "application/json", "User-Agent": "xscraper-watch/1.0"})
        try:
            with urllib.request.urlopen(req, timeout=15):
                return True
        except urllib.error.HTTPError as e:
            detail = e.read()
            if e.code == 429:
                time.sleep(float(json.loads(detail or b"{}").get("retry_after", 1)) + 0.2)
                continue
            log(f"Discord 回 HTTP {e.code}：{detail[:200]!r}")
            return False
        except urllib.error.URLError as e:
            log(f"連不上 Discord：{e.reason}")
            time.sleep(3)
    return False


async def check_once(cfg, args):
    """跑一輪：每個帳號看第一頁、找新貼文、送 Discord。
    回傳 (成功抓到資料的帳號數, 是否有登入)；是否有登入在沒有任何頁面載入成功時是 None。"""
    ok = 0
    logged_in = None
    async with async_playwright() as p:
        browser, ctx = await open_browser(p, args.state)
        try:
            for i, user in enumerate(cfg["users"]):
                if i:
                    await asyncio.sleep(3)  # 帳號之間稍微隔開
                info = {}
                try:
                    rows = await scrape(ctx, "user", user, scrolls=0, log=lambda m: None, info=info)
                except NotLoggedIn:
                    raise
                except Exception as e:
                    log(f"@{user} 出錯：{e!r}")
                    continue
                if "logged_in" in info:
                    logged_in = bool(logged_in) or info["logged_in"]
                if not rows:
                    log(f"@{user} 沒抓到任何貼文（截圖在 debug.png）")
                    continue
                ok += 1

                seen = load_seen("user", user)
                if seen is None:
                    save_seen("user", user, set(rows))
                    log(f"@{user} 第一次檢查：記下 {len(rows)} 則當基準")
                    continue
                new = find_new(rows, seen)
                sent = 0
                for r in new:
                    if not discord_send(cfg["discord_webhook"], to_message(r, cfg), args.dry_run):
                        break  # 送失敗：這則和之後的下一輪再送
                    seen.add(r["id"])
                    sent += 1
                    await asyncio.sleep(1)  # Discord webhook 有速率限制
                save_seen("user", user, seen)
                if new:
                    log(f"@{user} 新貼文 {len(new)} 則，送出 {sent} 則" +
                        ("" if sent == len(new) else "，其餘下一輪再送"))
            await save_state(ctx, args.state)
        finally:
            await browser.close()
    return ok, logged_in


async def main_async(args):
    alerted = False
    while True:
        started = time.time()
        cfg = load_config(args.config)
        if not cfg["discord_webhook"] and not args.dry_run:
            sys.exit("沒有 Discord webhook：在 watch.json 填 discord_webhook，或設環境變數 DISCORD_WEBHOOK_URL")

        problem = None
        try:
            ok, logged_in = await check_once(cfg, args)
            log(f"這輪完成：{ok}/{len(cfg['users'])} 個帳號正常" + ("，未登入" if logged_in is False else ""))
            if cfg["users"] and ok == 0:
                problem = "這一輪所有帳號都沒抓到資料，可能被擋或 X 改版了"
            elif logged_in is False:
                problem = ("登入已失效，目前用未登入模式繼續監看（每個帳號只看得到最新 5 則、私人帳號看不到）。"
                           "請用 make_state.py 更新 x_state.json")
        except NotLoggedIn as e:
            problem = str(e)
        except Exception as e:
            problem = f"執行出錯：{e!r}"

        if problem:
            log(problem)
            if not alerted:
                alerted = discord_send(cfg["discord_webhook"], f"⚠️ xscraper：{problem}", args.dry_run)
        elif alerted:
            discord_send(cfg["discord_webhook"], "✅ xscraper 恢復正常", args.dry_run)
            alerted = False

        if args.once:
            return
        wait = max(30.0, cfg["interval_minutes"] * 60 - (time.time() - started))
        log(f"{wait / 60:.1f} 分鐘後再檢查")
        await asyncio.sleep(wait)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", type=Path, default=HERE / "watch.json")
    ap.add_argument("--state", type=Path, default=HERE / "x_state.json")
    ap.add_argument("--once", action="store_true", help="只跑一輪")
    ap.add_argument("--dry-run", action="store_true", help="不送 Discord，只印出來")
    args = ap.parse_args()
    if not args.config.exists():
        sys.exit(f"找不到 {args.config}：照 watch.example.json 複製一份改")
    if not args.state.exists():
        sys.exit(f"找不到 {args.state}：先用 make_state.py 產生")
    if sys.platform.startswith("linux") and not os.environ.get("DISPLAY"):
        sys.exit("沒有螢幕：用 ./watch.sh 執行（會自動套 xvfb-run 虛擬螢幕）")
    asyncio.run(main_async(args))


if __name__ == "__main__":
    main()
