"""Quick check (standard library only): is there a finished candle the watch-only model hasn't handled? Prints yes or no."""
import json, os, time
import engine as E

OUT = os.environ.get("WATCH_FILE", "watch.json")


def load():
    st = {}
    if os.path.exists(OUT):
        with open(OUT) as f:
            st = json.load(f)
    return {"bars": {}, "trades": [], "model": {}, **st}


def due(st, now):
    start = int(now) // E.H4 * E.H4
    last = lambda k: max(b for b in (start - E.H4, start - 2 * E.H4) if E.close_time(k, "score", b) <= now)
    return any(st["bars"].get(k) != last(k) for k in E.MARKETS)


if __name__ == "__main__":
    print("yes" if due(load(), time.time()) else "no")
