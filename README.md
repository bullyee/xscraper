# x-scraper

用已登入的 Chrome 打開 X（Twitter）頁面，讀網頁自己收到的資料，抓某個帳號的貼文或搜尋結果，輸出 CSV，或只列出新貼文的網址。

- 第一頁的推文嵌在 HTML 裡（伺服器端渲染），往下捲的頁是網頁打的 GraphQL；兩種都直接讀回應內容，不解析畫面。
- `x-client-transaction-id`、`queryId`、`features` 都由網頁自己的 JS 處理。
- X 會對 headless 瀏覽器回 403，所以開的是有視窗的 Chrome；Linux 伺服器上用 Xvfb 虛擬螢幕（`run.sh`）。

> 這是讀 X 網頁內部資料的做法，不是官方 API，違反 X 的服務條款，帳號可能被限制。X 改版時資料格式也可能跟著變。

## 安裝（Linux）

需要 Google Chrome 和 Xvfb（`sudo apt install xvfb`）。

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m playwright install chromium
```

## 登入憑證

Playwright 開的瀏覽器登不進 X，所以改用平常瀏覽器裡的 cookie：

1. 用平常的瀏覽器打開 x.com（已登入），F12 → Application → Cookies → `https://x.com`
2. 複製 `auth_token` 和 `ct0` 的 Value
3. `python make_state.py`，照提示貼上（輸入時不顯示），產生 `x_state.json`
4. 放到跟 `scrape.py` 同一個資料夾，`chmod 600 x_state.json`

`x_state.json` 等同帳號密碼，已在 `.gitignore` 排除。在瀏覽器登出 X 會讓它失效，要重做一次。

## 用法

```bash
./run.sh user XDevelopers --scrolls 20 --out xdev.csv     # 某帳號的貼文
./run.sh search "playwright lang:zh" --scrolls 10 --out search.csv
./run.sh user XDevelopers --new                           # 只印上次之後的新貼文網址
```

- `--new`：只看第一頁，紀錄存在 `seen/`；第一次執行只建立基準，之後只把新貼文網址印到 stdout（其他訊息在 stderr）。
- CSV 欄位：`id, created_at, author, text, likes, retweets, replies, quotes, bookmarks, views, is_retweet, is_reply, url`
- 執行時會印出 X 回傳的額度（`x-rate-limit-remaining`）。實測每個帳號：時間軸 250 次 / 15 分鐘、搜尋 50 次 / 15 分鐘；`--new` 不吃這個額度。
