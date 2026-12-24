"""One cloud scan: read prices, find signals, push phone alerts, write data.json. Holds no account data."""
import json, os, sys, time, urllib.request
from concurrent.futures import ThreadPoolExecutor
import engine as E

OUT = os.environ.get("DATA_FILE", "data.json")
TOPIC = os.environ.get("NTFY_TOPIC", "")
SITE = os.environ.get("SITE_URL", "")
RISK, MAX_DRIFT = 100.0, 0.25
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
    if a["bar"] != g["bar"] or (now > g["closed"] + E.H4 and a["newer"]):
        return "expired", "The entry window has closed."
    if held:
        return "blocked", "On hold: " + E.held_text(held)
    drift = g["side"] * (price - g["price"]) / g["stop"]
    if abs(drift) > MAX_DRIFT:
        return "moved", f"Price is {abs(drift):.2f}R away from the signal. Don't chase it."
    return "ready", ""


def ticket(g, price):
    """Entry, SL, TP and size as they should be typed into the platform."""
    m = E.MARKETS[g["market"]]
    f = lambda v: f"{v:,.{m['dp']}f}"
    away, toward = ("below", "above") if g["side"] == 1 else ("above", "below")
    size = RISK / g["stop"]
    lines = [f"Entry: about {f(price)}",
             f"SL: {f(price - g['side'] * g['stop'])} ({f(g['stop'])} {away} entry)",
             f"TP: {f(price + 2 * g['side'] * g['stop'])} ({f(2 * g['stop'])} {toward} entry)",
             f"Size: {size:.{m['size_dp']}f} {m['unit']} (about ${size * price:,.0f} position)",
             f"Risk ${RISK:.0f} to make ${2 * RISK:.0f}. {E.SYSTEMS[g['system']]['name']}."]
    if g["market"].startswith("X"):
        lines.append("If your platform's price differs, keep the same SL and TP distances from your entry.")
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
    for g in signals:
        if g["market"] in markets:
            g["status"], g["why"] = status(g, markets[g["market"]][g["system"]], markets[g["market"]]["price"], now,
                                           markets[g["market"]].get("held"))
        if g.get("status") == "ready" and g["id"] not in sent and now - markets[g["market"]]["updated"] < 60:
            try:
                alert(g, markets[g["market"]]["price"])
                sent[g["id"]] = now              # recorded only after a successful push, so failures retry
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
        json.dump(dict(last_ok=now if len(errors) < 2 else old.get("last_ok"), errors=errors, down=down, markets=markets, signals=signals[:60], sent=sent,
                       meta=E.MARKETS, systems=E.SYSTEMS, trigger=E.TRIGGER), f)
    print("scanned", {k: round(m["score"]["value"], 2) for k, m in markets.items()}, "signals", [(g["id"], g.get("status")) for g in signals[:4]], "errors", errors, "held", [k for k, m in markets.items() if m.get("held")])
    return 1 if failed or len(errors) == 2 else 0


if __name__ == "__main__":
    if "--test" in sys.argv:
        px = E.fetch("BTC")
        title, body = ticket(dict(market="BTC", system="score", side=-1, stop=3 * E.atr(px["h4"])[-1]), px["h4"][-1][4])
        push("TEST, not a real trade: " + title, body, 4)
    sys.exit(main())
