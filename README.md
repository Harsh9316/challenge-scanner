# Challenge scanner
Scans gold, silver, BTC and ETH about every 10 minutes with GitHub Actions, sends phone alerts through ntfy, and shows results on a GitHub Pages dashboard.

- `engine.py`: strategy rules and price feeds. `scan_once.py`: one scan. `docs/index.html`: the dashboard. Results are saved on the `watch` branch.
- The alert channel is the repository secret `NTFY_TOPIC`. Trades and balance stay in the browser and are never uploaded.
- 4-hour Fair Value Gap signals (`FVG` in `engine.py`) run next to the main rules from 28 Dec 2026, to cut the chance of running out of time.
- `mfp.py`: read-only link to the trading platform (repository secret `MFP_KEY`) for live prices, position size and account messages. Account state in `data.json` is encrypted.
- Running the `scan` workflow with `positions` ticked sends the open trades, their SL and TP and the worst case to the phone, silently. Nothing about them is logged.
- Recent daily gold and silver candles are built from hourly ones, because the feed's own daily candles can be zeros or too narrow.
- It never places trades. Not financial advice.

`watch.py` is a paper test of a learned model (`model.json`). It runs in its own workflow after the real scan, its alerts start with WATCH ONLY, and its record is `watch.json` on the `watch` branch.
