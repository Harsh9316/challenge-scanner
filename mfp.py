"""Read-only link to the trading platform: live prices, balance and open trades.

Only GET requests are made. The repository, its logs and data.json are public, so nothing about the account is printed or saved in the clear:
errors are reduced to a short code, and the little state needed between scans is encrypted with the API key.
"""
import json, os, subprocess, time, urllib.error, urllib.parse, urllib.request

BASE = os.environ.get("MFP_BASE", "https://developers.myfundedperpetuals.com")
KEY = os.environ.get("MFP_KEY", "").strip()
START, PASS_AT, FAIL_AT = 5000, 5400, 4750      # Level 2
MARKET = {k: f"binance|{k}USDT" for k in ("XAU", "XAG", "BTC", "ETH")}


class ReadError(Exception):
    pass


def get(path, **query):
    url = BASE + path + ("?" + urllib.parse.urlencode(query) if query else "")
    req = urllib.request.Request(url, headers={"Authorization": "Bearer " + KEY, "User-Agent": "challenge-scanner"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.load(r)["data"]
    except urllib.error.HTTPError as e:
        raise ReadError(f"HTTP {e.code}") from None
    except Exception as e:
        raise ReadError(type(e).__name__) from None


def quote(k, feed_price):
    """Live bid and ask, or ReadError if they are old, missing or far from the scanner's own price."""
    q = get(f"/v1/markets/{urllib.parse.quote(MARKET[k], safe='')}/quote")
    bid, ask = q.get("bid"), q.get("ask")
    if not bid or not ask or bid > ask or abs(time.time() - q["time"] / 1000) > 90 or abs((bid + ask) / 2 / feed_price - 1) > 0.015:
        raise ReadError("unusable quote")
    return bid, ask


def account():
    """Balance, equity, status and open trades of the $5,000 evaluation account."""
    rows = [a for a in get("/v1/accounts") if a["stage"] == "evaluation" and a["starting_balance"] == START]
    live = [a for a in rows if a["status"] == "active"] or sorted(rows, key=lambda a: a["created_at"])[-1:]
    if len(live) != 1:
        raise ReadError(f"{len(live)} matching accounts")
    a = get("/v1/accounts/" + urllib.parse.quote(live[0]["id"], safe=""))
    risk = a.get("risk") or {}
    return dict(id=a["id"], status=a["status"], balance=a["balance"], equity=risk.get("equity") if risk.get("marks_complete") else None,
                trades=get("/v1/positions", account_id=a["id"]))


def closed(account_id):
    return {p["id"]: p for p in get("/v1/positions", account_id=account_id, status="closed", limit=20)}


def report(a):
    """Phone text with the real numbers of every open trade, and what is left if every stop loss is hit. For the phone only, never for the log."""
    exits = {(o["symbol"], o.get("bracket_role")): o.get("trigger_price") for o in get("/v1/orders", account_id=a["id"], status="working")}
    usd = lambda v: f"{'+' if v >= 0 else '-'}${abs(v):,.2f}"
    lines, worst, unprotected = [f"Balance ${a['balance']:,.2f}" + ("" if a["equity"] is None else f", equity ${a['equity']:,.2f}")], a["balance"], []
    for t in a["trades"]:
        sign, sym = 1 if t["side"] == "long" else -1, t["symbol"]
        at = lambda role: (lambda p: "none" if p is None else f"{p:,.10g} ({usd(sign * (p - t['entry_price']) * t['size'])})")(exits.get((sym, role)))
        sl = exits.get((sym, "stop_loss"))
        if sl is None:
            unprotected.append(sym)
        else:
            worst += min(0, sign * (sl - t["entry_price"]) * t["size"])
        lines += ["", f"{'BUY' if sign == 1 else 'SELL'} {t['size']:g} {sym} at {t['entry_price']:,.10g}, {t['leverage']}x", f"SL {at('stop_loss')}", f"TP {at('take_profit')}"]
    lines.append("")
    if not a["trades"]:
        lines.append("No open trades.")
    elif unprotected:
        lines.append(f"NO STOP LOSS on {', '.join(unprotected)}. Set one now.")
    else:
        lines.append(f"If every SL is hit: about ${worst:,.0f} before fees, {'$%d above' % (worst - FAIL_AT) if worst > FAIL_AT else 'BELOW'} the ${FAIL_AT:,} fail line.")
    return "Your positions", "\n".join(lines)


def _openssl(flags, data):
    env = {**os.environ, "MFP_KEY": KEY}
    return subprocess.run(["openssl", "enc", "-aes-256-cbc", "-pbkdf2", "-a", "-A", "-pass", "env:MFP_KEY", *flags], input=data, env=env,
                          capture_output=True, check=True, timeout=10).stdout


def seal(state):
    return _openssl(["-salt"], json.dumps(state).ljust(600).encode()).decode()      # padded, so the length says nothing


def unseal(text):
    """Saved state, or None when there is none or the key was replaced."""
    try:
        return json.loads(_openssl(["-d"], text.encode())) if text else None
    except Exception:
        return None


def changes(a, old, read_closed=closed):
    """Phone messages for what changed since the last scan, and the new state. old=None only records the starting point."""
    old, first = old or {}, old is None
    now_open = {t["id"]: [t["symbol"], t["side"], t["size"], t["entry_price"]] for t in a["trades"]}
    before, flags, out = old.get("open", {}), dict(old.get("flags", {})), []
    side = lambda s: "Sell" if s == "short" else "Buy"
    if not first:
        for i, (sym, s, size, entry) in now_open.items():
            if i not in before:
                out.append((f"Trade opened: {side(s)} {sym}", f"{side(s)} {size:g} {sym} at {entry:,.10g}. Check on the platform that SL and TP are both set.", 4))
        gone = [i for i in before if i not in now_open]
        done = read_closed(a["id"]) if gone else {}
        why = dict(take_profit="TP was hit", stop_loss="SL was hit", user="You closed it", liquidation="It was liquidated", reversal="It was reversed", system="The platform closed it")
        for i in gone:
            p, (sym, s, size, _) = done.get(i, {}), before[i]
            r = p.get("realized_pnl")
            out.append((f"Trade closed: {side(s)} {sym}" + ("" if r is None else f", {'+' if r >= 0 else '-'}${abs(r):,.2f}"),
                        why.get(p.get("close_reason"), "It is no longer open") + ".", 5))
    if a["status"] != flags.get("status"):
        if a["status"] == "passed" and not first:
            out.append(("Level passed", "The platform marks this level as passed. Don't place another trade until the next level is open.", 5))
        if a["status"] in ("failed", "closed") and not first:
            out.append(("Level ended", f"The platform marks this account as {a['status']}. Check it on the platform.", 5))
        flags["status"] = a["status"]
    e = a["equity"]
    if e is not None and a["status"] == "active":
        for name, hit, clear, title, body in (
                ("near_pass", e >= PASS_AT - 50, e < PASS_AT - 100, "Close to passing", f"Equity is about ${e:,.0f}. The level passes when it touches ${PASS_AT:,}."),
                ("near_fail", e <= FAIL_AT + 50, e > FAIL_AT + 100, "Close to the fail line", f"Equity is about ${e:,.0f}. The level fails if it touches ${FAIL_AT:,}. Don't open another trade.")):
            if hit and not flags.get(name):
                flags[name] = True
                out.append((title, body, 5))
            elif clear:
                flags[name] = False
    return out, dict(open=now_open, flags=flags)
