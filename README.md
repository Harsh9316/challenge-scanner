# Challenge scanner
Scans gold, silver, BTC and ETH about every 10 minutes with GitHub Actions, sends phone alerts through ntfy, and shows results on a GitHub Pages dashboard.

- `engine.py`: strategy rules and price feeds. `scan_once.py`: one scan. `docs/index.html`: the dashboard. Results are saved on the `watch` branch.
- The alert channel is the repository secret `NTFY_TOPIC`. Trades and balance stay in the browser and are never uploaded.
- Four systems, all 1:2: 4-hour score, daily breakout, big candle, 4-hour breakout buys (`SYSTEMS` in `engine.py`). The last two share one trade per market. 4-hour breakout sells were replaced by the big candle rule on 30 Dec 2026. 4-hour FVG alerts (1:4) run next to them, one per market. At most 3 trades open.
- `mfp.py`: read-only link to the trading platform (repository secret `MFP_KEY`) for live prices, position size and account messages. Account state in `data.json` is encrypted.
- It never places trades. Not financial advice.

`watch.py` is a paper test of a learned model (`model.json`). It runs in its own workflow after the real scan, its alerts start with WATCH ONLY, and its record is `watch.json` on the `watch` branch.
