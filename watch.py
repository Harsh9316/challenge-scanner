"""Watch-only model alerts. Runs after the real scan, never places or changes a real signal, and keeps a paper record in watch.json."""
import json, os, sys, time, warnings
import numpy as np, pandas as pd
from numpy.lib.stride_tricks import sliding_window_view as SW
import engine as E
from scan_once import push
from watch_due import OUT, due, load

warnings.filterwarnings("ignore")
HERE = os.path.dirname(os.path.abspath(__file__))
COST = {"XAU": .0004, "XAG": .001, "BTC": .0012, "ETH": .0012}
STOP_ATR, TARGET = 3, 2


def bars(key):
    """4-hour candles with volume and taker buys where the feed has them; the last one may still be forming."""
    f = E.MARKETS[key]["feed"]
    if f.endswith("=F"):
        rows = [(*b, np.nan, np.nan) for b in E.group(E._yahoo(f, "60m", "180d"), E.H4)]
    else:
        raw = E._get(f"https://data-api.binance.vision/api/v3/klines?symbol={f}&interval=4h&limit=1000")
        rows = [(r[0] // 1000, *map(float, r[1:6]), float(r[9])) for r in raw]
    return frame(rows)


def frame(rows):
    d = pd.DataFrame(rows, columns=["t", "open", "high", "low", "close", "vol", "tb"]).set_index("t")
    d.index = pd.to_datetime(d.index, unit="s")
    return d.astype(float)


def atr(d):
    pc = d.close.shift()
    return pd.concat([d.high - d.low, (d.high - pc).abs(), (d.low - pc).abs()], axis=1).max(axis=1).ewm(alpha=1 / 14, adjust=False).mean()


def own(d):
    a = atr(d)
    return sum(((d.close - d.close.shift(k)) / (a * k ** .5)).clip(-2, 2) for k in (10, 20, 40, 80)) / 4


def roll(x, n, f):
    o = np.full(len(x), np.nan)
    o[n - 1:] = f(SW(x, n))
    return o


def entropy(q):
    b = (q > 0).astype(int)
    w = b[:, :-2] * 4 + b[:, 1:-1] * 2 + b[:, 2:]
    pr = np.stack([(w == i).mean(1) for i in range(8)], 1)
    return -(pr * np.log(pr + 1e-9)).sum(1)


def cycle(q):
    F = np.abs(np.fft.rfft((q - q.mean(1, keepdims=True)) * np.hanning(64), axis=1)) ** 2
    return F[:, 1:].max(1) / F[:, 1:].sum(1)


def cycle_slope(q):
    t = np.arange(64)
    F = np.fft.rfft(q - (q[:, :1] + (q[:, -1:] - q[:, :1]) * t / 63), axis=1)
    k = np.abs(F[:, 1:9]).argmax(1) + 1
    Z = F[np.arange(len(q)), k]
    return np.real(Z * (np.exp(2j * np.pi * k * 70 / 64) - np.exp(2j * np.pi * k * 63 / 64))) * 2 / 64


def feats(d, p):
    """The 50 measurements per candle: (direction-dependent, direction-free). Must stay identical to the tested version."""
    O, H, L, C = (d[k].values for k in ("open", "high", "low", "close"))
    c, A, lp = d.close, atr(d).values, np.log(d.close.values)
    r = np.r_[0, np.diff(lp)]
    rs, S, U = pd.Series(r), [], []
    for k in (1, 3, 6, 12, 24, 42, 90, 180):
        S.append((C - c.shift(k).values) / (A * k ** .5))
    for w in (10, 20, 40):
        P = np.linalg.pinv(np.vander((np.arange(w) - (w - 1)) / w, 4, increasing=True))
        for i in (1, 2, 3):
            S.append(roll(lp - lp.mean(), w, lambda q: q @ P[i]) / (A / C * w ** .5))
    for k in (20, 50, 200):
        S.append((C - c.ewm(span=k, adjust=False).mean().values) / A)
    S.append(((c - c.rolling(20).mean()) / c.rolling(20).std()).values)
    up, dn = rs.clip(lower=0).ewm(alpha=1 / 14).mean(), (-rs.clip(upper=0)).ewm(alpha=1 / 14).mean()
    S.append((100 * up / (up + dn) - 50).values)
    for k in (20, 60, 120):
        S.append(((c - d.low.rolling(k).min()) / (d.high.rolling(k).max() - d.low.rolling(k).min()) - .5).values)
    S += [(C - O) / A, ((np.minimum(O, C) - L) - (H - np.maximum(O, C))) / A, rs.rolling(60).skew().values]
    S.append(rs.gt(0).astype(int).groupby((np.sign(rs) != np.sign(rs.shift())).cumsum()).cumcount().values * np.sign(r))
    S += [own(d).values, own(p).reindex(d.index, method="ffill").values,
          ((p.close - p.close.shift(3)) / atr(p)).reindex(d.index, method="ffill").values]
    dl = 2 * d.tb - d.vol
    S += [(dl / d.vol).values, (dl.rolling(20).sum() / d.vol.rolling(20).sum()).values]
    U.append(roll(r, 60, lambda q: (q[:, 1:] * q[:, :-1]).mean(1) / (q ** 2).mean(1)))
    U.append((rs.rolling(10).std() / rs.rolling(100).std()).values)
    U.append(((d.high.rolling(20).max() - d.low.rolling(20).min()) / A / 20 ** .5).values)
    U.append((pd.Series(A / C) / pd.Series(A / C).rolling(500, min_periods=200).median()).values)
    U.append((.5 * np.log(pd.Series(lp).diff(8).rolling(120).var() / rs.rolling(120).var()) / np.log(8)).values)
    U.append(((c - c.shift(20)).abs() / c.diff().abs().rolling(20).sum()).values)
    U += [rs.rolling(120).kurt().values, roll(r, 60, entropy), roll(r, 64, cycle)]
    S.append(roll(lp, 64, cycle_slope) / (A / C))
    ph = np.log(d.high / d.low)
    U.append((1 + np.log(ph.rolling(30).sum() / np.log(d.high.rolling(30).max() / d.low.rolling(30).min())) / np.log(60)).values)
    U += [(d.vol / d.vol.rolling(180).median()).values, (d.vol.rolling(10).mean() / d.vol.rolling(60).mean()).values]
    U += [d.index.hour.values.astype(float), d.index.dayofweek.values.astype(float)]
    dv = pd.Series(lp) - pd.Series(lp).rolling(60).mean()
    U.append(-((dv.diff() * dv.shift()).rolling(120).mean() / (dv.shift() ** 2).rolling(120).mean()).values)
    return np.stack(S, 1).astype("f4"), np.stack(U, 1).astype("f4")


def predict(M, x):
    """Average R the model expects for one row of measurements."""
    b = [0 if np.isnan(v) else int(np.searchsorted(np.array(e, "f4"), v)) + 1 for v, e in zip(x, M["edges"])]
    f = M["base"]
    for levels, leaf in M["trees"]:
        n = 0
        for J, K in levels:
            n = n * 2 + (1 if J[n] >= 0 and b[J[n]] > K[n] else 0)
        f += leaf[n]
    return f


def settle(tr, d, cost):
    """Close a paper trade on finished candles d; same rules as the test (stop first if both are touched, gaps fill at the open)."""
    s, en, risk = tr["side"], tr["entry"], tr["stop"]
    sl, tp = en - s * risk, en + s * TARGET * risk
    for t, b in d[d.index >= pd.Timestamp(tr["bar"], unit="s")].iterrows():
        lo, hi = (b.low, b.high) if s > 0 else (-b.high, -b.low)
        first = t == pd.Timestamp(tr["bar"], unit="s")
        if lo <= s * sl:
            px = sl if first else s * min(s * sl, s * b.open)
        elif hi >= s * tp:
            px = tp
        else:
            continue
        return dict(tr, exit=px, closed=int(t.timestamp()), R=round((s * (px - en) - cost * en) / risk, 3))
    return tr


def message(k, side, entry, stop):
    m = E.MARKETS[k]
    f = lambda v: f"{v:,.{m['dp']}f}"
    return (f"WATCH ONLY, don't trade: {'BUY' if side > 0 else 'SELL'} {m['name']}",
            f"The new model expects a move {'up' if side > 0 else 'down'}. This is a paper test, NOT one of your trades.\n"
            f"Paper entry: {f(entry)}\nPaper SL: {f(entry - side * stop)}\nPaper TP: {f(entry + side * TARGET * stop)}\n"
            "Only place trades from alerts that don't say WATCH ONLY.")


def step(k, d, p, M, st, now, send):
    """Handle one market. d and p include the candle that is still forming."""
    done = lambda q, x: x[[E.close_time(q, "score", int(t.timestamp())) <= now for t in x.index]]
    h, hp = done(k, d), done(E.MARKETS[k]["partner"], p)
    bar = int(h.index[-1].timestamp())
    st["trades"] = [settle(t, h, COST[k]) if t["market"] == k and "R" not in t else t for t in st["trades"]]
    if st["bars"].get(k) == bar:
        return
    nxt = d[d.index > h.index[-1]]
    if not len(nxt):                                   # the next candle hasn't started (market closed), so try again later
        return
    G, Q = feats(h, hp)
    pr = {s: predict(M, np.r_[G[-1] * s, Q[-1]].astype("f4")) for s in (1, -1)}
    side = max(pr, key=pr.get)
    if pr[side] >= M["cut"] and not any(t["market"] == k and "R" not in t for t in st["trades"]):
        entry, stop = float(nxt.open.iloc[0]), STOP_ATR * float(atr(h).iloc[-1])
        send(*message(k, side, entry, stop), 2)            # low priority: shows in ntfy without ringing, as the user asked
        st["trades"].append(dict(market=k, side=side, entry=entry, stop=stop, bar=int(nxt.index[0].timestamp()), sent=int(now), model=round(pr[side], 3)))
    st["bars"][k], st["model"][k] = bar, {"buy": round(pr[1], 3), "sell": round(pr[-1], 3)}   # saved only after a successful alert, so failures retry


def main():
    st, now, bad = load(), time.time(), 0
    if not due(st, now):
        print("watch: nothing new")
        return 0
    M, data = json.load(open(os.path.join(HERE, "model.json"))), {}
    for pair in (("BTC", "ETH"), ("XAU", "XAG")):
        try:
            data = {k: bars(k) for k in pair}
            for k in pair:
                step(k, data[k], data[E.MARKETS[k]["partner"]], M, st, now, push)
        except Exception as e:
            bad = 1
            print("watch failed for", pair, type(e).__name__, str(e)[:120])
    with open(OUT, "w") as f:
        json.dump(st, f)
    print("watch: needs", round(M["cut"], 3), st["model"], "paper trades", len(st["trades"]))
    return bad


if __name__ == "__main__":
    if "--test" in sys.argv:
        d = bars("BTC")
        t, b = message("BTC", 1, float(d.close.iloc[-1]), STOP_ATR * float(atr(d).iloc[-1]))
        push("TEST: " + t, b, 5)
        sys.exit(0)
    sys.exit(main())
