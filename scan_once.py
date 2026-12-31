"""One cloud scan: read prices, find signals, push phone alerts, write data.json. Holds no account data."""
import json, os, sys, time, urllib.request
from concurrent.futures import ThreadPoolExecutor
import engine as E
import mfp as P

OUT = os.environ.get("DATA_FILE", "data.json")
TOPIC = os.environ.get("NTFY_TOPIC", "")
SITE = os.environ.get("SITE_URL", "")
RISK, MAX_DRIFT, BEGIN = 100.0, 0.25, 5000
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
    if g["system"] != "fvg" and g["system"] not in E.SYSTEMS:
        return "expired", "This kind of alert was switched off."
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


def ticket(g, price, live=False, balance=None):
    """Entry, TP, SL and size as they should be typed into the platform. live: price is the platform's own. balance: closed balance, if known."""
    m = E.MARKETS[g["market"]]
    f = lambda v: f"{v:,.{m['dp']}f}"
    risk = RISK if balance is None else E.risk_now(balance, BEGIN, RISK)
    o, goal = E.order(g, price, risk), g.get("target", 2)
    amount = lambda x: f"{x['size']:.{m['size_dp']}f} {m['unit']}"
    tp_sign, sl_sign = ("+", "-") if g["side"] == 1 else ("-", "+")
    lines = [f"Margin: Isolated, {o['lev']}x",
             "Order: Market",
             f"Side: {o['side']}",
             f"Size: {amount(o)} (${risk:.0f} risk)"]
    if balance is None:
        lines.append(f"If your balance is below ${BEGIN - RISK / 2:,.0f}: {amount(E.order(g, price, RISK / 2))} (${RISK / 2:.0f} risk)")
    lines += [f"Take profit: {f(o['tp'])}",
              f"Stop loss: {f(o['sl'])}",
              "",
              (f"Your platform's live price: {f(price)}. " if live else f"Platform price not available, so these are for an entry at {f(price)} on the scanner's own feed. ")
              + f"If your entry differs: TP = entry {tp_sign} {f(goal * g['stop'])}, SL = entry {sl_sign} {f(g['stop'])}.",
              f"Skip it if the price has moved more than {f(MAX_DRIFT * g['stop'])} from {f(price)}.",
              f"Check: order value about ${o['value']:,.0f}, margin about ${o['margin']:,.0f}.",
              f"Risk ${risk:.0f} to make ${goal * risk:.0f}. {E.NAMES[g['system']]['name']}.",
              f"Level 2 passes when your equity touches ${P.PASS_AT:,}."]
    return f"{'BUY' if g['side'] == 1 else 'SELL'} {m['name']} ({g['market']})", "\n".join(lines)


def alert(g, price, acct=None):
    live = False
    if P.KEY:
        try:
            bid, ask = P.quote(g["market"], price)
            price, live = (ask if g["side"] == 1 else bid), True
        except P.ReadError as e:
            print("platform price:", e, flush=True)
    title, body = ticket(g, price, live, acct and acct["balance"])
    if acct is None:
        body += "\nSkip it if you already have 2 trades open."
    elif len(acct["trades"]) >= 2:
        body = "SKIP THIS ONE: you already have 2 trades open.\n" + body
    push(title + " now", body)


def read_account(old, sent, now):
    """Read the platform account and push what changed. Returns (account or None, encrypted state). Never raises, so signals always go on."""
    private = old.get("private")
    if not P.KEY:
        return None, private
    try:
        a = P.account()
    except Exception as e:
        print("platform account:", e if isinstance(e, P.ReadError) else type(e).__name__, flush=True)
        sent.setdefault("acct-down", now)
        if now - sent["acct-down"] > 2 * 3600 and "acct-warned" not in sent:
            try:
                push("Platform account can't be read", "Trade alerts still work, but they show both sizes and account updates are off. The API key may have been removed.", 3)
                sent["acct-warned"] = now
            except Exception:
                pass
        return None, private
    sent.pop("acct-down", None)
    sent.pop("acct-warned", None)
    try:
        news, state = P.changes(a, P.unseal(private))
        for title, body, priority in news:
            push(title, body, priority)
        private = P.seal(state)                      # saved only after every push worked, so failures retry
    except Exception as e:
        print("account update failed:", type(e).__name__, flush=True)
    return a, private


def main():
    old = {}
    if os.path.exists(OUT):
        with open(OUT) as f:
            old = json.load(f)
    now, failed = time.time(), False
    fvg_open = old.get("fvg_open", {})               # FVG trades alerted and either really open or still in their entry window, so each market has one at a time
    signals, sent, markets, errors = old.get("signals", []), old.get("sent", {}), old.get("markets", {}), {}
    down = old.get("down", {})
    acct, private = read_account(old, sent, now)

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
            if k in fvg_open:
                if acct is None:                 # platform not readable: assume the alert was taken, as before
                    over = E.fvg_closed(fvg_open[k], data[k]["h1"])
                else:
                    over = E.fvg_untaken(fvg_open[k], now, [(1 if t["side"] == "long" else -1, t["opened_at"] / 1000) for t in acct["trades"] if t["symbol"] == k])
                if over:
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
                alert(g, markets[g["market"]]["price"], acct)
                sent[g["id"]] = now              # recorded only after a successful push, so failures retry
                if g["system"] == "fvg":
                    fvg_open[g["market"]] = dict(side=g["side"], entry=markets[g["market"]]["price"], stop=g["stop"], target=g["target"], sent=int(now), t=int(now) // E.HOUR * E.HOUR + E.HOUR)
            except Exception as e:
                failed = True
                print("push failed:", type(e).__name__, flush=True)
    if "Gold and silver" not in errors:
        held = markets["XAU"].get("held")
        try:
            if held and now - held > HELD_WARN and now - sent.get(HELD, 0) >= 86400:     # at most one message a day
                push("Gold and silver signals are on hold", E.held_text(held) + " Signals restart on their own when prices are complete again. "
                     "This is normal on a US market holiday. Bitcoin and Ethereum are not affected.", 4)
                sent[HELD] = now
        except Exception as e:
            failed = True
            print("push failed:", type(e).__name__, flush=True)
    sent = {k: t for k, t in sent.items() if now - t < 40 * 86400}
    with open(OUT, "w") as f:
        json.dump(dict(last_ok=now if len(errors) < 2 else old.get("last_ok"), errors=errors, down=down, markets=markets, signals=signals[:60], sent=sent, fvg_open=fvg_open, fvg_start=E.FVG["start"], private=private,
                       meta=E.MARKETS, systems=E.NAMES, trigger=E.TRIGGER), f)
    print("scanned", {k: round(m["score"]["value"], 2) for k, m in markets.items()}, "signals", [(g["id"], g.get("status")) for g in signals[:4]], "errors", errors, "held", [k for k, m in markets.items() if m.get("held")])
    return 1 if failed or len(errors) == 2 else 0


if __name__ == "__main__":
    if "--positions" in sys.argv:                    # sends the open trades to the phone, silently; the public log only says whether it worked
        try:
            push(*P.report(P.account()), 2)
            print("positions sent")
        except Exception as e:
            print("positions:", e if isinstance(e, P.ReadError) else type(e).__name__)
            sys.exit(1)
        sys.exit(0)
    if "--test" in sys.argv:                         # public log: say only what works, never account values
        k, acct = "XAU", None
        feed = E.fetch(k)["h4"]
        try:
            acct = P.account()
            print("TEST account: read ok, status", acct["status"], "| balance is the level start:", acct["balance"] == P.START, "| equity readable:", acct["equity"] is not None)
        except Exception as e:
            print("TEST account:", e if isinstance(e, P.ReadError) else type(e).__name__)
        for m in E.MARKETS:
            try:
                bid, ask = P.quote(m, E.fetch(m)["h4"][-1][4])
                print("TEST quote", m, bid, ask)
            except Exception as e:
                print("TEST quote", m, e if isinstance(e, P.ReadError) else type(e).__name__)
        g, price, live = dict(market=k, system="score", side=-1, stop=3 * E.atr(feed)[-1]), feed[-1][4], False
        try:
            price, live = P.quote(k, price)[0], True
        except Exception:
            pass
        title, body = ticket(g, price, live, acct and acct["balance"])
        push("TEST, not a real trade: " + title, body, 4)
    sys.exit(main())
