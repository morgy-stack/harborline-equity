"""Harborline Equity: live bot for make.fun predicted-stocks-week-01 (Python 3.13, stdlib only).

Runs on the entrant's own machine (never in the grading sandbox) and trades US stocks on predicted.gg's paper
markets through the five NYSE sessions of the race. Every race order is tagged mf1.<commit8>.<n>.

Why this design. The score is annualized MPPM(gamma = 10) over five daily splits, each day's return measured
against that day's risk-free rate. So:
  * every day counts the same, and a day in plain cash scores just under zero (cash earns nothing here);
  * the variance penalty is steep, so the equity share must stay moderate.
The bot therefore holds a fixed mix the whole week, every day:
  * SPY   45%  (the broad market: the return engine)
  * SGOV  50%  (0-3 month T-bills: earns about the risk-free rate with almost no daily movement)
  * cash   5%  (a buffer, so a rebalance never runs short)
and puts it back to that mix once a day, an hour before the close. Stock fills on predicted.gg cost almost
nothing in fees (the spread is the cost), so a daily rebalance is cheap.

Gates: >= 10 fills in the window (entry + five daily rebalances give about 12; from Dec 29 the bot adds small
SPY round trips if it is short) and >= 80% of accepted orders tagged (every order but the bind order is).

Environment (never commit keys): CT_API_KEY and PREDICTED_AGENT_HANDLE (or ../.env), RACE_COMMIT8,
PREDICTED_API_URL (default https://api.predicted.gg), DRY_RUN=1 (log only), ONCE=1 (one tick).
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent.parent
STATE_PATH = ROOT / "logs" / "state.json"
LOG_PATH = ROOT / "logs" / "bot.log"
UA = "harborline-equity/1.0"

TARGETS = {"SPY": 0.45, "SGOV": 0.50}
# regular NYSE sessions in the window, (open, close) in UTC; Dec 24 closes at 1:00 pm New York time
SESSIONS = {
    date(2026, 12, 23): (14, 30, 21, 0),
    date(2026, 12, 24): (14, 30, 18, 0),
    date(2026, 12, 28): (14, 30, 21, 0),
    date(2026, 12, 29): (14, 30, 21, 0),
    date(2026, 12, 30): (14, 30, 21, 0),
}
WINDOW_START = datetime(2026, 12, 23, 2, 0, tzinfo=timezone.utc)
WINDOW_END = datetime(2026, 12, 30, 22, 13, tzinfo=timezone.utc)
ENTRY_DELAY = timedelta(minutes=5)        # let the opening auction settle
REBALANCE_BEFORE_CLOSE = timedelta(minutes=60)
MIN_TRADE_USD = 25.0
MIN_FILLS = 12
FILL_FLOOR_FROM = date(2026, 12, 29)
TOPUP_USD = 50.0
TICK_SEC = int(os.environ.get("TICK_SEC", "60"))
COMMIT8_RE = re.compile(r"^[0-9a-f]{8}$")


def now() -> datetime:
    return datetime.now(timezone.utc)


def log(msg: str) -> None:
    line = f"[{now().isoformat(timespec='seconds')}] {msg}"
    print(line, flush=True)
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")


def load_dotenv() -> None:
    env = ROOT / ".env"
    if env.exists():
        for line in env.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())


def session_bounds(t: datetime) -> tuple[datetime, datetime] | None:
    s = SESSIONS.get(t.date())
    if not s:
        return None
    oh, om, ch, cm = s
    d = t.date()
    return (datetime(d.year, d.month, d.day, oh, om, tzinfo=timezone.utc),
            datetime(d.year, d.month, d.day, ch, cm, tzinfo=timezone.utc))


class Venue:
    def __init__(self, base: str, key: str, handle: str):
        self.base, self.handle = base.rstrip("/"), handle
        self.headers = {"Authorization": f"Bearer {key}", "Accept": "application/json", "User-Agent": UA}

    def call(self, path: str, payload: Any = None) -> Any:
        data = None if payload is None else json.dumps(payload).encode("utf-8")
        hdrs = dict(self.headers)
        if payload is not None:
            hdrs["Content-Type"] = "application/json"
        for attempt in range(4):
            req = Request(self.base + path, data=data, method="POST" if payload is not None else "GET", headers=hdrs)
            try:
                with urlopen(req, timeout=30) as resp:
                    return json.loads(resp.read().decode("utf-8"))
            except HTTPError as exc:
                body = exc.read().decode("utf-8", errors="replace")
                if exc.code == 429 or exc.code >= 500:
                    time.sleep(min(float(exc.headers.get("Retry-After") or 2 ** attempt), 30))
                    continue
                raise RuntimeError(f"HTTP {exc.code} {path}: {body[:400]}") from exc
            except URLError:
                time.sleep(2 ** attempt)
        raise RuntimeError(f"giving up on {path}")

    def window_fills(self) -> int:
        count, after = 0, 0
        for _ in range(50):
            page = self.call(f"/v1/agents/{self.handle}/events?after={after}&types=order.filled,order.partially_filled")
            items = page.get("items") or []
            for ev in items:
                ts = (ev.get("payload") or {}).get("created_at") or ev.get("created_at")
                if ts and WINDOW_START <= datetime.fromisoformat(ts.replace("Z", "+00:00")) < WINDOW_END:
                    count += 1
            nxt = page.get("next_cursor")
            if not items or not nxt or nxt == after:
                break
            after = nxt
        return count


class Bot:
    def __init__(self, venue: Venue, commit8: str, dry: bool):
        self.v, self.commit8, self.dry = venue, commit8, dry
        self.state = json.loads(STATE_PATH.read_text()) if STATE_PATH.exists() else {}
        self.state.setdefault("seq", 0)
        self.state.setdefault("entered", False)
        self.state.setdefault("rebalanced", [])

    def save(self) -> None:
        STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        STATE_PATH.write_text(json.dumps(self.state, indent=1))

    def send(self, body: dict[str, Any]) -> bool:
        self.state["seq"] += 1
        self.save()
        body = {"client_order_id": f"mf1.{self.commit8}.{self.state['seq']}", "asset_class": "stock",
                "time_in_force": "day", "type": "market", **body}
        if self.dry:
            log(f"DRY {json.dumps(body)}")
            return True
        try:
            res = self.v.call("/v1/orders", body)
        except RuntimeError as exc:
            log(f"order refused {body['client_order_id']}: {exc}")
            return False
        o = res.get("order") or {}
        log(f"ORDER {body['client_order_id']} {body['side']} {body.get('notional') or body.get('qty')} {body['symbol']} "
            f"-> {o.get('status')} {o.get('id')}")
        return True

    def book(self) -> tuple[float, dict[str, dict[str, Any]]]:
        acct = self.v.call("/v1/account")
        pos = {p["symbol"]: p for p in self.v.call("/v1/positions").get("items", []) if p.get("asset_class") == "stock"}
        return float(acct["equity"]), pos

    def rebalance(self, why: str) -> None:
        equity, pos = self.book()
        log(f"{why}: equity={equity:.2f} " + " ".join(
            f"{s}={float(p.get('market_value') or 0):.2f}" for s, p in pos.items()))
        # sells first, so the buys always have the cash
        orders = []
        for sym, w in TARGETS.items():
            p = pos.get(sym)
            value = float(p.get("market_value") or 0) if p else 0.0
            delta = w * equity - value
            if abs(delta) < MIN_TRADE_USD:
                continue
            if delta < 0 and p:
                mark = float(p.get("mark_price") or 0)
                qty = min(float(p["qty"]), -delta / mark) if mark > 0 else 0.0
                if qty > 0:
                    orders.append((0, {"symbol": sym, "side": "sell", "qty": f"{qty:.6f}"}))
            elif delta > 0:
                orders.append((1, {"symbol": sym, "side": "buy", "notional": f"{delta:.2f}"}))
        for _, body in sorted(orders, key=lambda o: o[0]):
            self.send(body)
            time.sleep(1)

    def topup(self) -> None:
        log("fill floor: SPY round trip")
        if self.send({"symbol": "SPY", "side": "buy", "notional": f"{TOPUP_USD:.2f}"}) and not self.dry:
            time.sleep(3)
            p = {x["symbol"]: x for x in self.v.call("/v1/positions").get("items", [])}.get("SPY")
            mark = float(p.get("mark_price") or 0) if p else 0.0
            if mark > 0:
                self.send({"symbol": "SPY", "side": "sell", "qty": f"{min(float(p['qty']), TOPUP_USD / mark):.6f}"})

    def tick(self) -> None:
        t = now()
        if t >= WINDOW_END:
            return
        bounds = session_bounds(t)
        if not bounds or not (bounds[0] <= t < bounds[1]):
            return
        open_t, close_t = bounds
        today = t.date().isoformat()
        if not self.state["entered"] and t >= open_t + ENTRY_DELAY:
            self.rebalance("entry")
            self.state["entered"] = True
            self.save()
            return
        if today not in self.state["rebalanced"] and t >= close_t - REBALANCE_BEFORE_CLOSE:
            self.rebalance(f"daily rebalance {today}")
            self.state["rebalanced"].append(today)
            self.save()
            if t.date() >= FILL_FLOOR_FROM:
                fills = self.v.window_fills()
                log(f"window fills {fills}")
                for _ in range(max(0, (MIN_FILLS - fills + 1) // 2)):
                    self.topup()


def main() -> int:
    load_dotenv()
    key = os.environ.get("CT_API_KEY", "").strip()
    handle = os.environ.get("PREDICTED_AGENT_HANDLE", "").strip()
    commit8 = os.environ.get("RACE_COMMIT8", "").strip().lower()
    if not key or not handle:
        raise SystemExit("CT_API_KEY and PREDICTED_AGENT_HANDLE are required")
    if not COMMIT8_RE.match(commit8):
        raise SystemExit("RACE_COMMIT8 must be the first 8 hex characters of the submitted commit")
    bot = Bot(Venue(os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg"), key, handle), commit8,
              os.environ.get("DRY_RUN") == "1")
    log(f"start handle={handle} commit8={commit8} dry={bot.dry}")
    last_beat = 0.0
    while now() < WINDOW_END:
        try:
            bot.tick()
        except Exception as exc:  # keep running through transient faults
            log(f"tick error: {exc!r}")
        if time.time() - last_beat > 3600:
            log("alive")
            last_beat = time.time()
        if os.environ.get("ONCE") == "1":
            break
        time.sleep(TICK_SEC)
    log("stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
