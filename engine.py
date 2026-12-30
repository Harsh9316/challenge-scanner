"""Strategy rules and price feeds. Standard library only."""
import json, time, urllib.request
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

HOUR, H4, DAY = 3600, 4 * 3600, 86400
NEW_YORK, INDIA = ZoneInfo("America/New_York"), ZoneInfo("Asia/Kolkata")
# lev is the highest leverage the platform offers in that market.
MARKETS = {
    "XAU": dict(name="Gold", feed="GC=F", partner="XAG", unit="XAU", dp=2, size_dp=2, lev=20),
    "XAG": dict(name="Silver", feed="SI=F", partner="XAU", unit="XAG", dp=3, size_dp=1, lev=5),
    "BTC": dict(name="Bitcoin", feed="BTCUSDT", partner="ETH", unit="BTC", dp=1, size_dp=4, lev=10),
    "ETH": dict(name="Ethereum", feed="ETHUSDT", partner="BTC", unit="ETH", dp=2, size_dp=3, lev=8),
}
SYSTEMS = {"score": dict(name="4-hour score", stop_atr=3, bar=H4), "breakout": dict(name="Daily breakout", stop_atr=2, bar=DAY),
           "big": dict(name="Big candle", stop_atr=2, bar=H4), "swing": dict(name="4-hour breakout", stop_atr=2, bar=H4)}
TRIGGER = 0.9
# These two often fire on the same candle with the same stop, so they share one trade per market.
ONE_SLOT = ("big", "swing")
BIG_BODY, BIG_TREND = 2, 180                          # candle body in ATRs, and the trend length in 4-hour candles (30 trading days)
MAX_OPEN = 3                                          # chosen by the user on 30 Dec 2026, with the switch from FVG to 4-hour breakouts
# Fair Value Gap trades: a real alert when price first returns to a gap. Switched back on by the user on 30 Dec 2026.
FVG = dict(name="4-hour FVG", target=4, valid=96 * HOUR, fresh=2 * HOUR, min_stop=1)
FVG_WINDOW = FVG["fresh"] + 1800                      # how long after the touch an alert can still be taken
NAMES = {**SYSTEMS, "fvg": dict(name=FVG["name"], bar=H4)}


def _get(url):
    err = None
    for i in range(3):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            return json.load(urllib.request.urlopen(req, timeout=12))
        except Exception as e:
            err = e
            time.sleep(1 + i)
    raise err


def _binance(sym, interval, limit=1000):
    rows = _get(f"https://data-api.binance.vision/api/v3/klines?symbol={sym}&interval={interval}&limit={limit}")
    return [(r[0] // 1000, *map(float, r[1:5])) for r in rows]


def _chart(sym, interval, rng, host="query1"):
    return _get(f"https://{host}.finance.yahoo.com/v8/finance/chart/{sym}?range={rng}&interval={interval}")["chart"]["result"][0]


def _yahoo(sym, interval, rng):
    return _bars(_chart(sym, interval, rng))


def _bars(r):
    q = r["indicators"]["quote"][0]
    return [b for b in zip(r["timestamp"], q["open"], q["high"], q["low"], q["close"]) if None not in b]


def group(bars, size):
    out = []
    for t, o, h, l, c in bars:
        k = t - t % size
        if out and out[-1][0] == k:
            p = out[-1]
            out[-1] = (k, p[1], max(p[2], h), min(p[3], l), c)
        else:
            out.append((k, o, h, l, c))
    return out


def futures_open(t):
    """Is the hour starting at t inside normal gold and silver trading hours (Sunday 18:00 to Friday 17:00 New York, minus 17:00-18:00)?"""
    d = datetime.fromtimestamp(t, NEW_YORK)
    w, h = d.weekday(), d.hour
    return h != 17 and (w < 4 or (w == 4 and h < 17) or (w == 6 and h >= 18))


def missing_since(bars, now):
    """Start of the first trading hour with no price, from the latest finished 4-hour candle onwards, or None if prices are complete.

    Hours still inside the feed's normal delay are ignored, except the one right after the finished candle: it proves the candle is complete.
    """
    have = {b[0] - b[0] % HOUR for b in bars}
    start = int(now - 12 * 60) // H4 * H4 - H4
    while not any(futures_open(start + i * HOUR) for i in range(4)):      # weekend: go back to the last candle that traded
        start -= H4
    for t in range(start, int(now), HOUR):
        due = t == start + H4 or t + HOUR + 15 * 60 <= now
        if due and futures_open(t) and t not in have:
            return t
    return None


def _hours(sym):
    """Hourly futures candles: (raw answer, bars, held). The feed sometimes leaves out recent hours, so an incomplete answer is asked for again."""
    best = None
    for i, (host, rng) in enumerate((("query1", "180d"), ("query2", "180d"), ("query1", "181d"), ("query2", "182d"))):
        if i:
            time.sleep(2)
        try:
            r = _chart(sym, "60m", rng, host)
            bars = _bars(r)
            held = missing_since(bars, time.time())
        except Exception:
            if best is None and i == 3:
                raise
            continue
        if held is None:
            return r, bars, None
        if best is None or held > best[2]:
            best = r, bars, held
    return best


def fetch(key):
    """Return {'h4': bars, 'd1': bars}; the last bar of each may still be forming. Futures add 'held' (see missing_since) and the live 'quote'."""
    f = MARKETS[key]["feed"]
    if f.endswith("=F"):
        daily = {}
        for b in _yahoo(f, "1d", "5y"):
            daily[b[0] - b[0] % DAY] = b
        r, hours, held = _hours(f)
        return dict(h4=group(hours, H4), d1=[(k, *b[1:]) for k, b in sorted(daily.items())], held=held, h1=hours[-200:],
                    quote=r["meta"].get("regularMarketPrice"))
    return dict(h4=_binance(f, "4h"), d1=_binance(f, "1d"), h1=_binance(f, "1h", 200))


def close_time(key, system, start):
    """When a bar is final. Futures get extra time because the free feed is delayed."""
    futures = MARKETS[key]["feed"].endswith("=F")
    if system != "breakout":
        return start + H4 + (12 * 60 if futures else 20)
    return start + (22 * 3600 + 15 * 60 if futures else DAY + 20)


def ema(x, alpha):
    out = [x[0]]
    for v in x[1:]:
        out.append(alpha * v + (1 - alpha) * out[-1])
    return out


def atr(bars):
    tr = [bars[0][2] - bars[0][3]]
    for p, b in zip(bars, bars[1:]):
        tr.append(max(b[2] - b[3], abs(b[2] - p[4]), abs(b[3] - p[4])))
    return ema(tr, 1 / 14)


def own_score(bars):
    c, a, out = [b[4] for b in bars], atr(bars), []
    for i in range(len(c)):
        if i < 80 or a[i] <= 0:
            out.append(None)
            continue
        out.append(sum(max(-2, min(2, (c[i] - c[i - k]) / (a[i] * k ** 0.5))) for k in (10, 20, 40, 80)) / 4)
    return out


def score_series(bars, partner):
    """60% own score + 40% partner's latest score at or before the same bar."""
    own, other, j, last, out = own_score(bars), own_score(partner), 0, None, []
    for i, b in enumerate(bars):
        while j < len(partner) and partner[j][0] <= b[0]:
            last = other[j]
            j += 1
        out.append(None if own[i] is None or last is None else 0.6 * own[i] + 0.4 * last)
    return out


def score_signals(s):
    out = [0]
    for p, v in zip(s, s[1:]):
        out.append(0 if p is None or v is None else 1 if v > TRIGGER >= p else -1 if v < -TRIGGER <= p else 0)
    return out


def breakout(bars):
    """Per-bar (signal, trend, 20-bar high, 20-bar low); levels exclude the bar itself. Used on daily and on 4-hour bars."""
    c = [b[4] for b in bars]
    e50, e200, out = ema(c, 2 / 51), ema(c, 2 / 201), []
    for i in range(len(bars)):
        if i < 200:
            out.append((0, 0, None, None))
            continue
        hi, lo = max(b[2] for b in bars[i - 20:i]), min(b[3] for b in bars[i - 20:i])
        trend = 1 if c[i] > e200[i] and e50[i] > e200[i] else -1 if c[i] < e200[i] and e50[i] < e200[i] else 0
        out.append((1 if trend == 1 and c[i] > hi else -1 if trend == -1 and c[i] < lo else 0, trend, hi, lo))
    return out


def big_candle(bars, partner):
    """(signal, trend, size needed next) for the last bar: an open-to-close move above BIG_BODY times the ATR before it, with the 30-day trend of both markets."""
    if len(bars) <= BIG_TREND + 1 or not partner:
        return 0, 0, None
    a, old = atr(bars), bars[-1 - BIG_TREND]
    then = [b[4] for b in partner if b[0] <= old[0]]
    if not then:
        return 0, 0, None
    own = bars[-1][4] - old[4]
    other = [b[4] for b in partner if b[0] <= bars[-1][0]][-1] - then[-1]
    trend = 1 if own > 0 and other > 0 else -1 if own < 0 and other < 0 else 0
    body = bars[-1][4] - bars[-1][1]
    return (trend if trend * body > BIG_BODY * a[-2] else 0), trend, BIG_BODY * a[-1]


def slot_taken(system, market, bar, running, signals):
    """Is this market's shared trade already running, or already signalled on this candle?"""
    return system in ONE_SLOT and (market in running or any(g["market"] == market and g["system"] in ONE_SLOT and g["bar"] == bar for g in signals))


def fvg_orders(bars):
    """Gaps left by 3-candle moves on the trend side of the 200-candle average: (time known, side, entry level, stop distance)."""
    a, e, out = atr(bars), ema([b[4] for b in bars], 2 / 201), []
    for i in range(340, len(bars)):
        (_, _, h0, l0, _), (_, _, h1, l1, _), (t, _, h, l, c) = bars[i - 2:i + 1]
        for side in (1, -1):
            gap = l - h0 if side == 1 else l0 - h
            if gap > 0.1 * a[i] and side * (c - e[i]) > 0:
                level = l if side == 1 else h
                far = (min(l0, l1) if side == 1 else max(h0, h1)) - side * 0.1 * a[i]
                stop = side * (level - far)
                if stop >= FVG["min_stop"] * a[i]:       # tighter stops lost money in tests: normal noise hits them
                    out.append((t + H4, side, level, stop))
    return out


def fvg_touches(key, data, now):
    """FVG levels that price has just reached for the first time, newest gap first."""
    m, out = data[key], []
    done = [b for b in m["h4"] if close_time(key, "score", b[0]) <= now]
    for t, side, level, stop in fvg_orders(done):
        if t + FVG["valid"] <= now:
            continue
        hit = next((b[0] for b in m["h1"] if t <= b[0] < t + FVG["valid"] and (b[3] <= level if side == 1 else b[2] >= level)), None)
        if hit is not None and hit > now - FVG["fresh"]:
            out.append(dict(id=f"{key}-fvg-{t}-{side}", market=key, system="fvg", side=side, bar=t, closed=hit, price=level, stop=stop, target=FVG["target"]))
    return out[::-1]


def closed_out(trade, bars):
    """Has an alerted trade reached its stop or target since the hour it was sent?"""
    s, en, r = trade["side"], trade["entry"], trade["stop"]
    return any((b[3] <= en - r or b[2] >= en + trade["target"] * r) if s == 1 else (b[2] >= en + r or b[3] <= en - trade["target"] * r)
               for b in bars if b[0] >= trade["t"])


def untaken(trade, now, opened, window=H4 - 900):
    """True once an alerted trade's entry window is over and no real trade was opened for it. opened: (side, time) of real open trades in that market."""
    taken = any(side == trade["side"] and t >= trade["sent"] - 900 for side, t in opened)
    return not taken and now > trade["sent"] + window


def analyse(key, data, now):
    """Evaluate all systems on finished bars only."""
    m, p = data[key], data[MARKETS[key]["partner"]]
    done = lambda k, s, bars: [b for b in bars if close_time(k, s, b[0]) <= now]
    h, hp, d = done(key, "score", m["h4"]), done(MARKETS[key]["partner"], "score", p["h4"]), done(key, "breakout", m["d1"])
    sc = score_series(h, hp)
    br, sw, big = breakout(d), breakout(h), big_candle(h, hp)
    hi, lo = max(b[2] for b in d[-20:]), min(b[3] for b in d[-20:])
    hi4, lo4 = max(b[2] for b in h[-20:]), min(b[3] for b in h[-20:])
    gaps = [x["held"] for x in (m, p) if x.get("held")]                   # the score uses both markets, so a gap in either holds both
    return dict(
        held=min(gaps) if gaps else None,
        price=(gaps and m.get("quote")) or m["h4"][-1][4], price_time=m["h4"][-1][0],
        score=dict(signal=score_signals(sc)[-1], value=sc[-1], prev=sc[-2], atr=atr(h)[-1], bar=h[-1][0], close=h[-1][4],
                   newer=m["h4"][-1][0] > h[-1][0]),
        breakout=dict(signal=br[-1][0], trend=br[-1][1], high=hi, low=lo, atr=atr(d)[-1], bar=d[-1][0], close=d[-1][4],
                      newer=m["d1"][-1][0] > d[-1][0]),
        big=dict(signal=big[0], trend=big[1], need=big[2], move=m["h4"][-1][4] - m["h4"][-1][1], atr=atr(h)[-1], bar=h[-1][0], close=h[-1][4],
                 newer=m["h4"][-1][0] > h[-1][0]),
        # Buys only: 4-hour breakout sells had no edge in 2020-2026.
        swing=dict(signal=max(0, sw[-1][0]), trend=sw[-1][1], high=hi4, low=lo4, atr=atr(h)[-1], bar=h[-1][0], close=h[-1][4],
                   newer=m["h4"][-1][0] > h[-1][0]),
        chart=[[b[0], b[4]] for b in m["h4"][-120:]],
    )


def held_text(since):
    return f"Prices have been missing since about {datetime.fromtimestamp(since, INDIA).strftime('%-I:%M %p on %-d %b')} (India time)."


def risk_now(balance, begin, risk):
    """Half risk while the closed balance is more than half a trade below the start, so a losing run leaves more attempts."""
    return risk / 2 if balance < begin - risk / 2 else risk


def order(g, price, risk):
    """What to type into the platform's order form for signal g at this price.

    Leverage only sets the margin, not the risk. It is lowered for wide stops so that liquidation stays about twice as far away as the stop loss.
    """
    m, goal = MARKETS[g["market"]], g.get("target", 2)
    size = round(risk / g["stop"], m["size_dp"])
    lev = max(1, min(m["lev"], int(0.5 * price / g["stop"])))
    return dict(side="Buy / Long" if g["side"] == 1 else "Sell / Short", lev=lev, size=size, value=size * price, margin=size * price / lev,
                tp=price + goal * g["side"] * g["stop"], sl=price - g["side"] * g["stop"])


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
