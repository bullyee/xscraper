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

- `--new`：只看第一頁，紀錄存在 `seen/`；第一次執行只建立基準，之後只把新貼文網址印到 stdout（其他訊息在 stderr）。新貼文用 ID 判斷（比上次看過最新的那則還新），舊貼文被設成置頂不會被當成新的。
- CSV 欄位：`id, created_at, author, text, likes, retweets, replies, quotes, bookmarks, views, is_retweet, is_reply, url`
- 執行時會印出 X 回傳的額度（`x-rate-limit-remaining`）。實測每個帳號：時間軸 250 次 / 15 分鐘、搜尋 50 次 / 15 分鐘；`--new` 不吃這個額度。

## 監看新貼文，推到 Discord

每 N 分鐘把清單裡的帳號看一遍，新貼文的網址換成 `fixupx.com`（Discord 裡預覽比較完整）送到 Discord webhook。

```bash
cp watch.example.json watch.json   # 填帳號清單、間隔、webhook
./watch.sh --once --dry-run        # 先試一輪，不送 Discord
./watch.sh                         # 一直跑
```

要長期跑，裝成 systemd 使用者服務（開機自動啟動、掛了自動重開，安裝步驟寫在 `xscraper.service` 開頭）：

```bash
systemctl --user status xscraper     # 狀態
systemctl --user restart xscraper    # 改了程式碼要重啟（只改 watch.json 不用）
systemctl --user stop xscraper       # 停掉；disable 則是取消開機啟動
tail -f watch.log                    # 看紀錄
```

`watch.json`：

| 欄位 | 說明 |
|---|---|
| `users` | 要監看的帳號（不含 @） |
| `interval_minutes` | 幾分鐘檢查一次（建議至少 5–10） |
| `discord_webhook` | Discord webhook 網址；環境變數 `DISCORD_WEBHOOK_URL` 會蓋過它 |
| `link_domain` | 網址要換成的網域，預設 `fixupx.com` |
| `message` | 訊息範本，`{author}` 換成帳號、`{url}` 換成連結。預設 `**📢 來自 @{author} 的新貼文！ 🔗 [連結]({url})**`：`**…**` 讓整行變粗體，`[連結](網址)` 會顯示成可點的「連結」，網址藏起來 |

- 每一輪重新讀 `watch.json`，改帳號清單不用重啟。
- 帳號第一次被檢查時只記基準，不會把舊貼文全部貼出來。
- 送進 Discord 成功才記為看過；送失敗的下一輪再送。
- 整輪都抓不到資料（被擋、X 改版），或登入失效時，在 Discord 發一次警告，恢復時再發一次。X 的個人頁沒登入也看得到（但每個帳號只有最新 5 則、私人帳號看不到），所以登入失效時會繼續用未登入模式監看。
- `watch.json` 裡有 webhook（拿到就能往你的頻道發訊息），已在 `.gitignore` 排除。
