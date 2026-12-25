# 台股服務：架構與運作（2026-12-25）

兩個模擬帳戶（上市、上櫃），每月換股一次，全部用 Python，不呼叫語言模型，沒有真實下單。
規則、數字與依據只寫在一個地方：`stock_radar/revenue_book.py` 開頭的說明與常數。

## 每日流程（舊 Mac launchd，`tools/stock_service.py`，台北時間）

| 時間 | 任務 | 做什麼 |
|---|---|---|
| 每日 06:30 | refresh | 母表、日曆、停牌處置 → 全市場日線 → 月營收 → 換股日選股（`revenue_book plan`）→ 公司業務 → 備份 → 網站 |
| 交易日 08:50 | notify | 換股日若 06:30 沒選出名單就再選一次；抓開盤前試撮價。不發訊息 |
| 交易日 08:55 | recheck | 發送早上訊息：只有換股日、持股快跌破停損、或名單沒產生才有 |
| 交易日 09:05／10:00／11:00／12:00／13:20 | intraday | 證交所免費報價檢查持股停損，一天最多一則 |
| 每日 18:00 | close | 同 refresh，另外結算兩個帳戶（`revenue_book run`）並發收盤報告 |
| 週六 10:00 | weekly | 週報：帳戶、漲最多的股票有沒有買、選股失效警戒 |
| 週日 20:00 | outlook | 下週有換股或持股接近停損才發 |

- 補跑的任務超過排定時間 5 分鐘就略過；同一時間只跑一個任務（`service.lock`）。
- 緊急停止：`touch ~/kid-agent-data/stock-radar/PAUSED`；`rm` 恢復。
- 標成 secondary 的步驟失敗不擋其他步驟，失敗名稱寫進當次紀錄，18:00 會發通知。
- 開盤後才產生的名單不會成交，該月不換股。
- 資料庫備份保留最近 14 份。

## 資料

- `market_days`：全市場日線（`prices` 上市、`otc` 上櫃）、本益比殖利率（`ratios`）、法人（`flows`，只供研究）。
- `metadata`：每個帳戶一組 `{revenue|otc_revenue}_{months,plan,account,runner,curve}`；`swing_retired` 是停用的波段帳戶結果。
- `paper_trades`、`paper_positions`、`scan_journal`：波段帳戶的歷史紀錄，程式已不再使用。
- 網站資料由 `export.py` 產生（`schema_version` 2，內容以 `tests/test_export.py` 為準），加密後才上傳。

## 改規則

1. 在 kidaiagent 用 `tools/stock_replay/` 做兩段驗證。
2. 改 `revenue_book.py`，帳戶的 `version` 要換新。
3. 在 kidaiagent 跑 `tools/stock_replay/live_accounts.py` 核對成績，再跑 `tools/diagnosis_floors.py stock <這個資料夾>` 更新 `floors.json`（沒跑測試會失敗）。

測試：`PYTHONPATH=. python3 -m unittest discover -s tests`，要用舊 Mac 服務自己的解譯器。
