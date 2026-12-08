"""用平常瀏覽器裡的 X cookie 做出 x_state.json（scrape.py / watch.py 用的登入狀態）。

被程式控制的瀏覽器（不管是 Playwright 內建的 Chromium 還是系統的 Chrome）在 X 登入頁會被當成
自動化而擋下，所以不在程式裡登入，改成直接拿平常瀏覽器已登入的 cookie。
x_state.json 是 Playwright 的 storage_state 格式。這支程式不需要 Playwright，Windows、Linux 都能跑。

1. 用平常的瀏覽器打開 x.com（要已登入）
2. F12 → Application（應用程式）→ Cookies → https://x.com
3. 複製 auth_token 和 ct0 的 Value
4. 跑：python make_state.py ，照提示貼上（輸入時畫面不會顯示）

x_state.json 等同帳號密碼：不要 commit、不要給別人。
"""
import json
import sys
import time
from getpass import getpass
from pathlib import Path

OUT = Path(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).parent / "x_state.json")


def ask(name):
    v = getpass(f"貼上 {name} 的值後按 Enter：").strip().strip('"')
    if not v:
        sys.exit(f"{name} 是空的")
    return v


auth_token = ask("auth_token")
ct0 = ask("ct0")
if len(auth_token) != 40:
    print(f"注意：auth_token 通常是 40 個字元，你貼的是 {len(auth_token)} 個，確定沒貼錯？")

expires = int(time.time()) + 365 * 24 * 3600
common = {"domain": ".x.com", "path": "/", "expires": expires, "secure": True}
state = {
    "cookies": [
        {"name": "auth_token", "value": auth_token, "httpOnly": True, "sameSite": "None", **common},
        {"name": "ct0", "value": ct0, "httpOnly": False, "sameSite": "Lax", **common},
    ],
    "origins": [],
}
OUT.write_text(json.dumps(state, indent=2), encoding="utf-8")
print(f"已存：{OUT.resolve()}")
