# Challenge scanner
Scans gold, silver, BTC and ETH about every 10 minutes with GitHub Actions, sends phone alerts through ntfy, and shows results on a GitHub Pages dashboard.

- `engine.py`: strategy rules and price feeds. `scan_once.py`: one scan. `docs/index.html`: the dashboard. Results are saved on the `watch` branch.
- The alert channel is the repository secret `NTFY_TOPIC`. Trades and balance stay in the browser and are never uploaded.
- It never places trades. Not financial advice.

`watch.py` is a paper test of a learned model (`model.json`). It runs in its own workflow after the real scan, its alerts start with WATCH ONLY, and its record is `watch.json` on the `watch` branch.
