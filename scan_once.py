"""One cloud scan: read prices, find signals, push phone alerts, write data.json. Holds no account data."""
import json, os, sys, time, urllib.request
from concurrent.futures import ThreadPoolExecutor
import engine as E

OUT = os.environ.get("DATA_FILE", "data.json")
TOPIC = os.environ.get("NTFY_TOPIC", "")
SITE = os.environ.get("SITE_URL", "")
RISK, MAX_DRIFT, BEGIN = 100.0, 0.25, 5000
CLOSE_AT = 5405          # Level 2: pass at $5,400 plus a $5 buffer
HELD, HELD_WARN = "held-metals", 2 * 3600      # warn once a price gap has lasted this long


def push(title, body, priority=5):
    if not TOPIC:
        raise RuntimeError("NTFY_TOPIC is not set")
    msg = dict(topic=TOPIC, title=title, message=body, priority=priority)
    if SITE:
        msg["click"] = SITE
    req = urllib.request.Request("https://ntfy.sh/", data=json.dumps(msg).encode(), headers={"Content-Type": "application/json"})
    urllib.request.urlopen(req, timeout=15).read()


def status(g, a, price, now, held=None):
    if g["system"] == "fvg":
        if now > g["closed"] + E.FVG["fresh"] + 1800:
            return "expired", "The entry window has closed."
    elif a["bar"] != g["bar"] or (now > g["closed"] + E.H4 and a["newer"]):
        return "expired", "The entry window has closed."
    if held:
        return "blocked", "On hold: " + E.held_text(held)
    drift = g["side"] * (price - g["price"]) / g["stop"]
    if abs(drift) > MAX_DRIFT:
        return "moved", f"Price is {abs(drift):.2f}R away from the signal. Don't chase it."
    return "ready", ""


def ticket(g, price):
    """Entry, SL, TP and size as they should be typed into the platform."""
    m, o = E.MARKETS[g["market"]], E.order(g, price, RISK)
    half = E.order(g, price, RISK / 2)
    f = lambda v: f"{v:,.{m['dp']}f}"
    goal = g.get("target", 2)
    tp_sign, sl_sign = ("+", "-") if g["side"] == 1 else ("-", "+")
    lines = [f"Margin: Isolated, {o['lev']}x",
             "Order: Market",
             f"Side: {o['side']}",
             f"Size: {o['size']:.{m['size_dp']}f} {m['unit']} (${RISK:.0f} risk)",
             f"If your balance is below ${BEGIN - RISK / 2:,.0f}: {half['size']:.{m['size_dp']}f} {m['unit']} (${RISK / 2:.0f} risk)",
             f"Take profit: {f(o['tp'])}",
             f"Stop loss: {f(o['sl'])}",
             "",
             f"Those prices are for an entry at {f(price)}. If yours differs: TP = entry {tp_sign} {f(goal * g['stop'])}, SL = entry {sl_sign} {f(g['stop'])}.",
             f"Check at full size: order value about ${o['value']:,.0f}, margin about ${o['margin']:,.0f}.",
             f"Risk ${RISK:.0f} to make ${goal * RISK:.0f}. {E.NAMES[g['system']]['name']}."]
    if g["system"] == "fvg":
        lines.append(f"Close everything as soon as your equity reaches ${CLOSE_AT:,}, even if TP isn't hit.")
    return f"{'BUY' if g['side'] == 1 else 'SELL'} {m['name']} ({g['market']})", "\n".join(lines)


def alert(g, price):
    title, body = ticket(g, price)
    push(title + " now", body + "\nSkip it if you already have 2 trades open.")


def main():
    old = {}
    if os.path.exists(OUT):
        with open(OUT) as f:
            old = json.load(f)
    now, failed = time.time(), False
    fvg_open = old.get("fvg_open", {})               # alerted FVG trades still running, so each market has one at a time
    signals, sent, markets, errors = old.get("signals", []), old.get("sent", {}), old.get("markets", {}), {}
    down = old.get("down", {})

    def grab(k):
        try:
            return k, E.fetch(k)
        except Exception as e:
            return k, e
    with ThreadPoolExecutor(4) as ex:
        data = dict(ex.map(grab, E.MARKETS))
    for pair, label in ((("XAU", "XAG"), "Gold and silver"), (("BTC", "ETH"), "Bitcoin and Ethereum")):     # one feed failing must not stop the other
        bad = [data[k] for k in pair if isinstance(data[k], Exception)]
        if bad:
            errors[label] = repr(bad[0])[:160]
            down.setdefault(label, now)
            if now - down[label] > 2 * 3600 and f"down-{label}" not in sent:
                push(f"{label}: no prices", "The scanner has had no prices for 2 hours, so it can't find signals there.", 3)
                sent[f"down-{label}"] = now
            continue
        down.pop(label, None)
        sent.pop(f"down-{label}", None)
        for k in pair:
            r = markets[k] = {**E.analyse(k, data, now), "updated": now}
            for sy, cfg in E.SYSTEMS.items():
                a, gid = r[sy], f"{k}-{sy}-{r[sy]['bar']}"
                if a["signal"] and not r["held"] and not any(g["id"] == gid for g in signals):
                    signals.insert(0, dict(id=gid, market=k, system=sy, side=a["signal"], bar=a["bar"], closed=E.close_time(k, sy, a["bar"]),
                                           price=a["close"], stop=cfg["stop_atr"] * a["atr"], seen=now))
            if k in fvg_open and E.fvg_closed(fvg_open[k], data[k]["h1"]):
                del fvg_open[k]
            if not r["held"] and k not in fvg_open:
                for g in E.fvg_touches(k, data, now):
                    if not any(x["id"] == g["id"] for x in signals):
                        signals.insert(0, dict(g, seen=now))
    for g in signals:
        if g["market"] in markets:
            g["status"], g["why"] = status(g, markets[g["market"]].get(g["system"]), markets[g["market"]]["price"], now,
                                           markets[g["market"]].get("held"))
        if g["system"] == "fvg" and g["market"] in fvg_open and g["id"] not in sent and g.get("status") == "ready":
            g["status"], g["why"] = "blocked", "An earlier FVG trade is still running in this market."
        if g.get("status") == "ready" and g["id"] not in sent and now - markets[g["market"]]["updated"] < 60:
            try:
                alert(g, markets[g["market"]]["price"])
                sent[g["id"]] = now              # recorded only after a successful push, so failures retry
                if g["system"] == "fvg":
                    fvg_open[g["market"]] = dict(side=g["side"], entry=markets[g["market"]]["price"], stop=g["stop"], target=g["target"], t=int(now) // E.HOUR * E.HOUR + E.HOUR)
            except Exception as e:
                failed = True
                print("push failed:", type(e).__name__, flush=True)
    if "Gold and silver" not in errors:
        held = markets["XAU"].get("held")
        try:
            if held and now - held > HELD_WARN and HELD not in sent:
                push("Gold and silver signals are on hold", E.held_text(held) + " Signals restart on their own when prices are complete again. "
                     "This is normal on a US market holiday. Bitcoin and Ethereum are not affected.", 4)
                sent[HELD] = now
            elif not held and HELD in sent:
                push("Gold and silver signals are back on", "Prices are complete again. Nothing to do.", 3)
                del sent[HELD]
        except Exception as e:
            failed = True
            print("push failed:", type(e).__name__, flush=True)
    sent = {k: t for k, t in sent.items() if now - t < 40 * 86400}
    with open(OUT, "w") as f:
        json.dump(dict(last_ok=now if len(errors) < 2 else old.get("last_ok"), errors=errors, down=down, markets=markets, signals=signals[:60], sent=sent, fvg_open=fvg_open, fvg_start=E.FVG["start"],
                       meta=E.MARKETS, systems=E.NAMES, trigger=E.TRIGGER), f)
    print("scanned", {k: round(m["score"]["value"], 2) for k, m in markets.items()}, "signals", [(g["id"], g.get("status")) for g in signals[:4]], "errors", errors, "held", [k for k, m in markets.items() if m.get("held")])
    return 1 if failed or len(errors) == 2 else 0


if __name__ == "__main__":
    if "--test" in sys.argv:
        px = E.fetch("BTC")
        title, body = ticket(dict(market="BTC", system="score", side=-1, stop=3 * E.atr(px["h4"])[-1]), px["h4"][-1][4])
        push("TEST, not a real trade: " + title, body, 4)
    sys.exit(main())
