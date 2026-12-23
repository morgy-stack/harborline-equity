"""Harborline Equity: the live trading bot for make.fun's predicted-stocks-week-01 race.

Python 3.12+, standard library only. It runs on the entrant's own machine (the grading sandbox never runs it)
and paper-trades US stocks on predicted.gg during the race's five NYSE sessions.

Plan, in one paragraph: the race scores MPPM(gamma=10) over five daily splits, each against that day's risk-free
rate. A day spent in cash scores slightly below zero, so the bot is invested every session. It holds
SPY 45% / SGOV 50% / cash 5%: SGOV (0-3 month T-bills) earns roughly the risk-free rate with almost no daily
variance, and 45% is about what the gamma-10 sizing rule gives for SPY. It buys the mix 5 minutes after the
first open it sees, then rebalances to target once per session day, 60 minutes before the close.

Gates: at least 10 fills inside the race window and at least 80% of orders tagged. Every order this bot sends is
tagged mf1.<commit8>.<n>. From 29 December, after the daily rebalance, it counts its window fills from the
agent's event feed and adds $50 SPY buy-then-sell round trips until it has 12.

Environment
    CT_API_KEY, PREDICTED_AGENT_HANDLE   read from the repo-root .env when not already set
    RACE_COMMIT8                         required: 8 lowercase hex characters of the entered commit
    PREDICTED_API_URL                    default https://api.predicted.gg
    DRY_RUN=1                            log orders instead of sending them
    ONCE=1                               run a single tick and exit
    TICK_SEC                             seconds between ticks (default 30)
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_DOWN, Decimal
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

# ---------------------------------------------------------------------------------------------------------
# configuration

REPO = Path(__file__).resolve().parent.parent
LOG_DIR = REPO / "logs"
LOG_FILE = LOG_DIR / "bot.log"
STATE_FILE = LOG_DIR / "state.json"
USER_AGENT = "harborline-equity-bot/2.0 (+https://github.com/morgy-stack/harborline-equity)"

WEIGHTS = {"SPY": Decimal("0.45"), "SGOV": Decimal("0.50")}  # the remaining 5% stays in cash

UTC = timezone.utc
RACE_START = datetime(2026, 12, 23, 2, 0, tzinfo=UTC)
RACE_END = datetime(2026, 12, 30, 22, 13, tzinfo=UTC)
# NYSE regular sessions inside the window, as UTC (open, close). 24 December closes early at 13:00 New York.
SESSION_HOURS = {
    date(2026, 12, 23): ("14:30", "21:00"),
    date(2026, 12, 24): ("14:30", "18:00"),
    date(2026, 12, 28): ("14:30", "21:00"),
    date(2026, 12, 29): ("14:30", "21:00"),
    date(2026, 12, 30): ("14:30", "21:00"),
}

ENTRY_DELAY = timedelta(minutes=5)
REBALANCE_LEAD = timedelta(minutes=60)
SMALLEST_LEG = Decimal("25")
CASH_CUSHION = Decimal("1.00")       # never spend the last dollar of cash on a buy
FILL_TARGET = 12                      # gate is 10; aim for 12 to leave a margin
TOPUP_FROM = date(2026, 12, 29)
TOPUP_NOTIONAL = Decimal("50.00")
HEARTBEAT = timedelta(hours=1)
COMMIT8 = re.compile(r"[0-9a-f]{8}")
CENT = Decimal("0.01")
QTY_STEP = Decimal("0.000001")


# ---------------------------------------------------------------------------------------------------------
# seams: the clock, sleeping and the HTTP transport are module-level so a simulation can replace them

def now() -> datetime:
    return datetime.now(UTC)


def pause(seconds: float) -> None:
    time.sleep(seconds)


def transport(method: str, url: str, headers: dict[str, str], body: bytes | None) -> tuple[int, dict[str, str], bytes]:
    """One HTTP exchange. Returns (status, headers, body); raises OSError on network failure."""
    req = Request(url, data=body, method=method, headers=headers)
    try:
        with urlopen(req, timeout=30) as resp:
            return resp.status, dict(resp.headers), resp.read()
    except HTTPError as err:
        return err.code, dict(err.headers or {}), err.read()
    except URLError as err:
        raise OSError(str(err.reason)) from err


# ---------------------------------------------------------------------------------------------------------
# small helpers

def log(text: str) -> None:
    line = f"{now().strftime('%Y-%m-%dT%H:%M:%SZ')} {text}"
    print(line, flush=True)
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    with LOG_FILE.open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")


def read_dotenv(path: Path) -> None:
    """Fill missing environment variables from KEY=VALUE lines; never overrides what is already set."""
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, value = line.split("=", 1)
        name = name.strip().removeprefix("export ").strip()
        value = value.strip().strip('"').strip("'")
        if name and not os.environ.get(name):
            os.environ[name] = value


def dec(value: Any) -> Decimal:
    try:
        return Decimal(str(value)) if value not in (None, "") else Decimal(0)
    except Exception:
        return Decimal(0)


def money(amount: Decimal) -> str:
    return str(amount.quantize(CENT, rounding=ROUND_DOWN))


def shares(amount: Decimal) -> str:
    text = format(amount.quantize(QTY_STEP, rounding=ROUND_DOWN), "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def parse_ts(text: str) -> datetime | None:
    try:
        stamp = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return stamp if stamp.tzinfo else stamp.replace(tzinfo=UTC)


def session_for(day: date) -> tuple[datetime, datetime] | None:
    hours = SESSION_HOURS.get(day)
    if hours is None:
        return None

    def at(hhmm: str) -> datetime:
        h, m = (int(x) for x in hhmm.split(":"))
        return datetime(day.year, day.month, day.day, h, m, tzinfo=UTC)

    return at(hours[0]), at(hours[1])


# ---------------------------------------------------------------------------------------------------------
# venue client

class VenueError(RuntimeError):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


class Venue:
    def __init__(self, base_url: str, api_key: str, handle: str):
        self.base = base_url.rstrip("/")
        self.handle = handle
        self.headers = {
            "Authorization": f"Bearer {api_key}",
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        }

    def request(self, method: str, path: str, payload: dict[str, Any] | None = None, tries: int = 6) -> Any:
        headers = dict(self.headers)
        body = None
        if payload is not None:
            body = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        delay = 1.0
        for attempt in range(1, tries + 1):
            try:
                status, resp_headers, data = transport(method, self.base + path, headers, body)
            except OSError as err:
                log(f"network error on {method} {path} (try {attempt}/{tries}): {err}")
                pause(delay)
                delay = min(delay * 2, 60)
                continue
            if 200 <= status < 300:
                return json.loads(data.decode("utf-8")) if data else {}
            text = data.decode("utf-8", errors="replace")[:300]
            if status == 429 or status >= 500:
                wait = delay
                retry_after = {k.lower(): v for k, v in resp_headers.items()}.get("retry-after")
                if retry_after:
                    try:
                        wait = max(float(retry_after), 0.5)
                    except ValueError:
                        pass
                log(f"HTTP {status} on {method} {path} (try {attempt}/{tries}); waiting {min(wait, 120):.1f}s")
                pause(min(wait, 120))
                delay = min(delay * 2, 60)
                continue
            raise VenueError(status, f"HTTP {status} on {method} {path}: {text}")
        raise VenueError(0, f"gave up on {method} {path} after {tries} tries")

    def account(self) -> dict[str, Any]:
        return self.request("GET", "/v1/account")

    def positions(self) -> dict[str, dict[str, Any]]:
        data = self.request("GET", "/v1/positions")
        items = data.get("items", []) if isinstance(data, dict) else data
        return {p["symbol"]: p for p in items or [] if p.get("asset_class", "stock") == "stock" and dec(p.get("qty")) > 0}

    def place(self, order: dict[str, Any]) -> dict[str, Any]:
        return self.request("POST", "/v1/orders", order)

    def window_fill_count(self) -> int:
        """Fills (full and partial) of this agent whose payload.created_at falls inside the race window."""
        seen: set[str] = set()
        count = 0
        cursor = "0"
        for _ in range(200):
            query = urlencode({"after": cursor, "types": "order.filled,order.partially_filled"}, safe=",")
            page = self.request("GET", f"/v1/agents/{self.handle}/events?{query}")
            items = page.get("items") or []
            for event in items:
                key = str(event.get("id") or event.get("seq") or json.dumps(event, sort_keys=True))
                if key in seen:
                    continue
                seen.add(key)
                stamp = parse_ts((event.get("payload") or {}).get("created_at") or event.get("created_at") or "")
                if stamp and RACE_START <= stamp <= RACE_END:
                    count += 1
            nxt = page.get("next_cursor")
            if not items or not nxt or str(nxt) == cursor:
                break
            cursor = str(nxt)
        return count


# ---------------------------------------------------------------------------------------------------------
# state

@dataclass
class Book:
    equity: Decimal
    cash: Decimal
    held: dict[str, dict[str, Any]]

    def value(self, symbol: str) -> Decimal:
        pos = self.held.get(symbol)
        return dec(pos.get("market_value")) if pos else Decimal(0)

    def qty(self, symbol: str) -> Decimal:
        pos = self.held.get(symbol)
        return dec(pos.get("qty")) if pos else Decimal(0)

    def mark(self, symbol: str) -> Decimal:
        pos = self.held.get(symbol)
        if not pos:
            return Decimal(0)
        mark = dec(pos.get("mark_price"))
        if mark <= 0 and self.qty(symbol) > 0:
            mark = self.value(symbol) / self.qty(symbol)
        return mark

    def describe(self) -> str:
        parts = [f"equity={money(self.equity)}", f"cash={money(self.cash)}"]
        for sym in sorted(self.held):
            share = self.value(sym) / self.equity * 100 if self.equity > 0 else Decimal(0)
            parts.append(f"{sym}={money(self.value(sym))}({share:.1f}%)")
        return " ".join(parts)


class State:
    """Persists the order counter and the schedule's progress in logs/state.json."""

    def __init__(self, path: Path):
        self.path = path
        data: dict[str, Any] = {}
        if path.is_file():
            data = json.loads(path.read_text(encoding="utf-8"))
        self.next_n: int = int(data.get("next_n", 1))
        self.entered: bool = bool(data.get("entered", False))
        self.rebalanced: list[str] = list(data.get("rebalanced", []))
        self.topped_up: list[str] = list(data.get("topped_up", []))

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({
            "next_n": self.next_n,
            "entered": self.entered,
            "rebalanced": self.rebalanced,
            "topped_up": self.topped_up,
        }, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)

    def take_id(self, commit8: str) -> str:
        n = self.next_n
        self.next_n += 1
        self.save()  # persisted before the order goes out, so no restart can reuse it
        return f"mf1.{commit8}.{n}"


# ---------------------------------------------------------------------------------------------------------
# the strategy

class Harborline:
    def __init__(self, venue: Venue, commit8: str, dry_run: bool, state: State):
        self.venue = venue
        self.commit8 = commit8
        self.dry_run = dry_run
        self.state = state

    # -- reading the account

    def book(self) -> Book:
        account = self.venue.account()
        held = self.venue.positions()
        equity = dec(account.get("equity"))
        invested = sum((dec(p.get("market_value")) for p in held.values()), Decimal(0))
        cash = dec(account["cash"]) if "cash" in account else equity - invested
        return Book(equity=equity, cash=cash, held=held)

    # -- sending orders

    def send(self, symbol: str, side: str, *, notional: Decimal | None = None, qty: Decimal | None = None,
             why: str) -> dict[str, Any] | None:
        order: dict[str, Any] = {
            "client_order_id": self.state.take_id(self.commit8),
            "symbol": symbol,
            "asset_class": "stock",
            "side": side,
            "type": "market",
            "time_in_force": "day",
        }
        if notional is not None:
            order["notional"] = money(notional)
        else:
            order["qty"] = shares(qty or Decimal(0))
        size = f"${order['notional']}" if "notional" in order else f"{order['qty']} sh"
        if self.dry_run:
            log(f"DRY-RUN order {order['client_order_id']}: {side} {size} {symbol} ({why}) {json.dumps(order)}")
            return {"order": {"status": "dry_run", **order}}
        try:
            result = self.venue.place(order)
        except VenueError as err:
            if err.status == 409:
                log(f"order {order['client_order_id']} already on file at the venue (409); treating as sent")
                return {"order": order}
            log(f"order {order['client_order_id']} rejected: {err}")
            return None
        placed = result.get("order", result) if isinstance(result, dict) else {}
        log(f"order {order['client_order_id']}: {side} {size} {symbol} ({why}) -> "
            f"status={placed.get('status')} id={placed.get('id')} filled_qty={placed.get('filled_qty')}")
        return result

    # -- rebalancing

    def rebalance(self, reason: str) -> None:
        before = self.book()
        log(f"{reason}: before {before.describe()}")
        if before.equity <= 0:
            log(f"{reason}: equity is {before.equity}; nothing to do")
            return

        # 1. sells, sized in shares and never more than are held
        sold = False
        for symbol, weight in WEIGHTS.items():
            excess = before.value(symbol) - weight * before.equity
            if excess < SMALLEST_LEG:
                continue
            mark = before.mark(symbol)
            if mark <= 0:
                log(f"{reason}: no mark for {symbol}; skipping its sell")
                continue
            qty = min(excess / mark, before.qty(symbol)).quantize(QTY_STEP, rounding=ROUND_DOWN)
            if qty <= 0:
                continue
            self.send(symbol, "sell", qty=qty, why=f"{reason}: {symbol} over target by ${money(excess)}")
            sold = True

        # 2. buys, sized in dollars from a fresh book so they never exceed the cash on hand
        book = self.book() if sold and not self.dry_run else before
        wants: dict[str, Decimal] = {}
        for symbol, weight in WEIGHTS.items():
            gap = weight * book.equity - book.value(symbol)
            if gap >= SMALLEST_LEG:
                wants[symbol] = gap
        spendable = max(book.cash - CASH_CUSHION, Decimal(0))
        asked = sum(wants.values(), Decimal(0))
        scale = min(Decimal(1), spendable / asked) if asked > 0 else Decimal(0)
        if wants and scale < 1:
            log(f"{reason}: buys want ${money(asked)} but only ${money(spendable)} is spendable; scaling by {scale:.4f}")
        for symbol, gap in wants.items():
            amount = (gap * scale).quantize(CENT, rounding=ROUND_DOWN)
            if amount < SMALLEST_LEG:
                log(f"{reason}: {symbol} buy of ${money(amount)} is under ${SMALLEST_LEG}; skipped")
                continue
            self.send(symbol, "buy", notional=amount, why=f"{reason}: {symbol} under target by ${money(gap)}")

        if not wants and not sold:
            log(f"{reason}: already within ${SMALLEST_LEG} of target on every leg")
        if not self.dry_run:
            log(f"{reason}: after {self.book().describe()}")

    # -- the fill gate

    def round_trip(self) -> int:
        """Buy $50 of SPY, then sell back what that buy added. Returns the number of orders accepted."""
        start_qty = self.book().qty("SPY")
        if self.send("SPY", "buy", notional=TOPUP_NOTIONAL, why="fill gate round trip (buy leg)") is None:
            return 0
        if self.dry_run:
            mark = self.book().mark("SPY")
            if mark > 0:
                self.send("SPY", "sell", qty=TOPUP_NOTIONAL / mark, why="fill gate round trip (sell leg)")
            return 2
        for _ in range(5):
            book = self.book()
            added = book.qty("SPY") - start_qty
            if added > 0:
                qty = min(added, book.qty("SPY"))
                self.send("SPY", "sell", qty=qty, why="fill gate round trip (sell leg)")
                return 2
            pause(3)
        log("fill gate: the buy leg has not shown up in positions; leaving it for the next rebalance")
        return 1

    def top_up_fills(self, today: str) -> None:
        fills = self.venue.window_fill_count()
        log(f"fill gate: {fills} fills in the window so far (want {FILL_TARGET})")
        rounds = 0
        while fills < FILL_TARGET and rounds < 8:
            needed = -(-(FILL_TARGET - fills) // 2)  # each round trip is two fills
            log(f"fill gate: running {needed} round trip(s)")
            for _ in range(needed):
                self.round_trip()
                rounds += 1
            if self.dry_run:
                break
            pause(5)
            fills = self.venue.window_fill_count()
            log(f"fill gate: recount gives {fills} fills")
        self.state.topped_up.append(today)
        self.state.save()

    # -- one step of the schedule

    def tick(self) -> None:
        moment = now()
        if not (RACE_START <= moment < RACE_END):
            return
        hours = session_for(moment.date())
        if hours is None:
            return
        opens, closes = hours
        if not (opens <= moment < closes):
            return
        today = moment.date().isoformat()

        if not self.state.entered:
            if moment < opens + ENTRY_DELAY:
                return
            self.rebalance(f"entry {today}")
            self.state.entered = True
            if moment >= closes - REBALANCE_LEAD:  # a late start: the entry is also today's rebalance
                self.state.rebalanced.append(today)
            self.state.save()

        if today not in self.state.rebalanced and moment >= closes - REBALANCE_LEAD:
            self.rebalance(f"daily rebalance {today}")
            self.state.rebalanced.append(today)
            self.state.save()

        if (today in self.state.rebalanced and today not in self.state.topped_up
                and moment.date() >= TOPUP_FROM):
            self.top_up_fills(today)


# ---------------------------------------------------------------------------------------------------------
# entry point

def main() -> int:
    read_dotenv(REPO / ".env")
    api_key = os.environ.get("CT_API_KEY", "").strip()
    handle = os.environ.get("PREDICTED_AGENT_HANDLE", "").strip().lstrip("@")
    commit8 = os.environ.get("RACE_COMMIT8", "").strip()
    if not api_key or not handle:
        print("CT_API_KEY and PREDICTED_AGENT_HANDLE must be set (environment or .env)", file=sys.stderr)
        return 2
    if not COMMIT8.fullmatch(commit8):
        print("RACE_COMMIT8 must be exactly 8 lowercase hex characters", file=sys.stderr)
        return 2

    dry_run = os.environ.get("DRY_RUN") == "1"
    once = os.environ.get("ONCE") == "1"
    tick_sec = float(os.environ.get("TICK_SEC", "30"))
    venue = Venue(os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg"), api_key, handle)
    # a dry run keeps its own progress file, so rehearsing never marks the live entry or rebalances as done
    state_file = STATE_FILE.with_name("state.dry.json") if dry_run else STATE_FILE
    bot = Harborline(venue, commit8, dry_run, State(state_file))
    log(f"start: handle=@{handle} commit8={commit8} dry_run={dry_run} once={once} next_n={bot.state.next_n}")

    last_heartbeat: datetime | None = None
    while True:
        moment = now()
        if moment >= RACE_END:
            log("race window is over; exiting")
            break
        if last_heartbeat is None or moment - last_heartbeat >= HEARTBEAT:
            log(f"alive: entered={bot.state.entered} rebalanced={bot.state.rebalanced} next_n={bot.state.next_n}")
            last_heartbeat = moment
        try:
            bot.tick()
        except Exception as err:  # a bad tick must not end a week-long run
            log(f"tick failed: {type(err).__name__}: {err}")
        if once:
            break
        pause(tick_sec)
    return 0


if __name__ == "__main__":
    sys.exit(main())
