"""用已登入的 Chrome 打開 X 頁面並往下捲，讀網頁自己收到的資料，把推文存成 CSV。

第一頁的推文嵌在 HTML 裡（伺服器端渲染），之後的頁是捲動時網頁打的 GraphQL；兩種都直接讀回應內容。
網頁自己的 JS 會處理 x-client-transaction-id、queryId、features，這支程式不用管。
X 會對 headless 瀏覽器回 403，所以預設開有視窗的 Chrome；Linux 伺服器上用 ./run.sh 套虛擬螢幕。

用法（Linux）：
  ./run.sh user XDevelopers --scrolls 20 --out xdev.csv
  ./run.sh search "playwright lang:zh" --scrolls 10 --out search.csv
  ./run.sh user XDevelopers --new        # 只印上次之後的新貼文網址

需要同資料夾的 x_state.json（在 Windows 用 make_state.py 從瀏覽器 cookie 產生）。
"""
import argparse
import asyncio
import csv
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

from playwright.async_api import async_playwright

HERE = Path(__file__).parent
FIELDS = ["id", "created_at", "author", "text", "likes", "retweets", "replies",
          "quotes", "bookmarks", "views", "is_retweet", "is_reply", "url"]


def g(o, *keys):
    """安全地往下取巢狀欄位，中間任何一層不存在就回 None。"""
    for k in keys:
        if not isinstance(o, dict):
            return None
        o = o.get(k)
    return o


def walk(o):
    """在很深的回應裡找出所有推文，不依賴確切路徑（X 常改結構）。跳過廣告推文。"""
    if isinstance(o, dict):
        tr = o.get("tweet_results")
        if isinstance(tr, dict) and "promotedMetadata" not in o:
            r = tr.get("result") or {}
            r = r.get("tweet", r)  # TweetWithVisibilityResults 會多包一層
            rest_id = r.get("rest_id") or tr.get("rest_id")
            if rest_id and ("details" in r or "full_text" in (r.get("legacy") or {})):
                yield rest_id, r
        for v in o.values():
            yield from walk(v)
    elif isinstance(o, list):
        for v in o:
            yield from walk(v)


JS_STR = re.compile(r'"((?:[^"\\]|\\.)*)"', re.S)


def embedded_payloads(html):
    """X 的第一頁是伺服器端渲染：GraphQL 回應的 JSON 被包成 JS 字串，嵌在 HTML 的 <script> 裡。
    找出所有以 {"data" 開頭的字串，解兩層（JS 字串 → JSON）。"""
    for m in re.finditer(r"<script[^>]*>(.*?)</script>", html, re.S):
        body = m.group(1)
        for start in re.finditer(r'"\{\\"data\\"', body):
            s = JS_STR.match(body, start.start())
            if not s:
                continue
            lit = re.sub(r"\\x([0-9a-fA-F]{2})", r"\\u00\1", s.group(1))  # JS 的 \xHH JSON 不認
            try:
                yield json.loads(json.loads('"' + lit + '"'))
            except ValueError:
                continue


def flatten(rest_id, t):
    """同時支援 2026 年底的新格式（details / counts）和舊格式（legacy）。"""
    lg = t.get("legacy") or {}
    cnt = t.get("counts") or {}
    det = t.get("details") or {}
    u = g(t, "core", "user_results", "result") or {}
    author = g(u, "core", "screen_name") or g(u, "legacy", "screen_name") or ""
    long_text = g(t, "note_tweet", "note_tweet_results", "result", "text")
    text = long_text or det.get("full_text") or lg.get("full_text", "")
    if det.get("created_at_ms"):
        created = datetime.fromtimestamp(int(det["created_at_ms"]) / 1000, tz=timezone.utc).isoformat()
    elif lg.get("created_at"):
        created = datetime.strptime(lg["created_at"], "%a %b %d %H:%M:%S %z %Y").isoformat()
    else:
        created = ""

    def num(k):
        return cnt.get(k, lg.get(k))

    return {
        "id": rest_id,
        "created_at": created,
        "author": author,
        "text": text,
        "likes": num("favorite_count"),
        "retweets": num("retweet_count"),
        "replies": num("reply_count"),
        "quotes": num("quote_count"),
        "bookmarks": num("bookmark_count"),
        "views": g(t, "views", "count"),
        "is_retweet": bool("retweeted_status_result" in lg or t.get("retweeted_tweet_results")
                           or text.startswith("RT @")),
        "is_reply": bool(lg.get("in_reply_to_status_id_str") or t.get("reply_to_results")),
        "url": f"https://x.com/{author or 'i'}/status/{rest_id}",
    }


async def run(args):
    # operation 名稱 X 會改（例如 UserTweets → UserOriginalsTimeline），所以用模式比對
    if args.mode == "user":
        url, op_re = f"https://x.com/{args.target}", re.compile(r"^User\w*(Tweets|Timeline)$")
    else:
        url, op_re = (f"https://x.com/search?q={quote(args.target)}&src=typed_query&f=live",
                      re.compile(r"Search"))

    rows = {}
    first_page = asyncio.Event()  # 第一個時間軸回應處理完就設起來

    async with async_playwright() as p:
        channel = None if args.browser == "chromium" else args.browser
        browser = await p.chromium.launch(headless=args.headless, channel=channel)
        ctx = await browser.new_context(storage_state=str(args.state))
        page = await ctx.new_page()

        def add_rows(data):
            added = 0
            for rest_id, t in walk(data):
                try:
                    row = flatten(rest_id, t)
                except (KeyError, ValueError, TypeError):
                    continue
                if args.mode == "user" and row["author"].lower() != args.target.lower():
                    continue
                if row["id"] not in rows:
                    rows[row["id"]] = row
                    added += 1
            return added

        async def on_response(resp):
            # 第一頁：伺服器端渲染，嵌在 HTML 裡
            if resp.request.resource_type == "document" and resp.frame == page.main_frame:
                try:
                    html = await resp.text()
                except Exception:
                    return
                added = sum(add_rows(d) for d in embedded_payloads(html))
                print(f"[HTML 第一頁] +{added} 則（共 {len(rows)}）", file=sys.stderr, flush=True)
                if added:
                    first_page.set()
                return
            # 之後的頁：捲動時網頁打的 GraphQL
            if "/graphql/" not in resp.url:
                return
            op = resp.url.split("?")[0].rsplit("/", 1)[-1]
            if not op_re.search(op):
                return
            if resp.status != 200:
                print(f"[{op}] HTTP {resp.status}", file=sys.stderr, flush=True)
                first_page.set()
                return
            try:
                data = await resp.json()
            except Exception:
                first_page.set()
                return
            added = add_rows(data)
            h = resp.headers
            reset = h.get("x-rate-limit-reset")
            reset = datetime.fromtimestamp(int(reset)).strftime("%H:%M") if reset else "?"
            print(f"[{op}] +{added} 則（共 {len(rows)}），額度剩 "
                  f"{h.get('x-rate-limit-remaining', '?')}/{h.get('x-rate-limit-limit', '?')}，"
                  f"{reset} 重置", file=sys.stderr, flush=True)
            first_page.set()

        page.on("response", on_response)
        await page.goto(url, wait_until="domcontentloaded")
        try:
            await asyncio.wait_for(first_page.wait(), timeout=25)
        except asyncio.TimeoutError:
            pass
        if "/login" in page.url or "/i/flow/login" in page.url:
            sys.exit("沒登入：x_state.json 失效了，用 make_state.py 從瀏覽器 cookie 重新產生")

        idle = 0
        for _ in range(args.scrolls):
            before = len(rows)
            await page.mouse.wheel(0, 4000)
            await page.wait_for_timeout(args.delay)
            idle = idle + 1 if len(rows) == before else 0
            if idle >= 4:  # 連續捲 4 次都沒新推文，當作到底了
                break

        if not rows:
            shot = HERE / "debug.png"
            await page.screenshot(path=str(shot), full_page=False)
            print(f"沒抓到推文，畫面截圖存在 {shot}（目前網址 {page.url}）", file=sys.stderr)

        await ctx.storage_state(path=str(args.state))  # ct0 可能換新，存回去
        os.chmod(args.state, 0o600)
        await browser.close()

    if args.new:
        report_new(args, rows)
        return

    out = Path(args.out)
    with out.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        w.writerows(sorted(rows.values(), key=lambda r: r["created_at"], reverse=True))
    print(f"共 {len(rows)} 則，存到 {out.resolve()}")


def report_new(args, rows):
    """只把上次之後新出現的貼文網址印到 stdout（舊到新），其他訊息印到 stderr。"""
    if not rows:
        sys.exit("這次沒抓到任何推文，不更新紀錄")
    seen_dir = HERE / "seen"
    seen_dir.mkdir(exist_ok=True)
    f = seen_dir / (re.sub(r"[^\w.-]+", "_", f"{args.mode}_{args.target}")[:100] + ".json")
    first = not f.exists()
    seen = set() if first else set(json.loads(f.read_text()))
    new = sorted((r for r in rows.values() if r["id"] not in seen), key=lambda r: int(r["id"]))
    if first:
        print(f"第一次執行：記下目前 {len(rows)} 則當基準，之後只印新的", file=sys.stderr)
    else:
        for r in new:
            print(r["url"], flush=True)
        print(f"新貼文 {len(new)} 則", file=sys.stderr)
    f.write_text(json.dumps(sorted(seen | set(rows), key=int)[-2000:]))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("mode", choices=["user", "search"])
    ap.add_argument("target", help="帳號（不含 @）或搜尋字串")
    ap.add_argument("--scrolls", type=int, default=20, help="最多捲幾次（預設 20）")
    ap.add_argument("--delay", type=int, default=2000, help="每次捲動後等幾毫秒（預設 2000）")
    ap.add_argument("--out", default="tweets.csv")
    ap.add_argument("--state", type=Path, default=HERE / "x_state.json")
    ap.add_argument("--browser", default="chrome", choices=["chrome", "chromium"],
                    help="chrome = 系統裝的 Google Chrome（預設）；chromium = Playwright 內建的")
    ap.add_argument("--headless", action="store_true",
                    help="用 headless 模式（X 目前會對 headless 回 403，通常別用）")
    ap.add_argument("--new", action="store_true",
                    help="只看第一頁、只印上次之後的新貼文網址（紀錄存在 seen/），不寫 CSV")
    args = ap.parse_args()
    if args.new:
        args.scrolls = 0
    if not args.state.exists():
        sys.exit(f"找不到 {args.state}，先在 Windows 跑 make_state.py")
    if sys.platform.startswith("linux") and not args.headless and not os.environ.get("DISPLAY"):
        sys.exit("沒有螢幕：用 ./run.sh 執行（會自動套 xvfb-run 虛擬螢幕）")
    asyncio.run(run(args))


if __name__ == "__main__":
    main()
