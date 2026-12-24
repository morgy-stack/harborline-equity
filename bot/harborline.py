"""Harborline Equity: the live trading bot for make.fun's predicted-stocks-week-01 race.

Python 3.12+, standard library only. It runs on the entrant's own machine (the grading sandbox never runs it)
and paper-trades US stocks on predicted.gg during the race's NYSE sessions.

Version 2, "levered intraday index". Plan, in one paragraph: only the top 25 of roughly a thousand entries are
paid, so the bot aims for the upper tail of the score rather than its middle. Each session it buys about 2x its
equity in two 3x index funds (UPRO on the S&P 500 and TQQQ on the Nasdaq-100, half each), 10 minutes after the
open, and holds them through the day. It takes profit and stands aside for the rest of the day once the day's
gain reaches +6%. Ten minutes before the close it sells both funds and parks the account in SGOV (0-3 month
T-bills), so it never carries leverage overnight and an opening gap can never reach a margin call. There is
no intraday stop: under MPPM(gamma=10) a stop also clips the winning days a top-25 finish needs.

Gates: at least 10 fills inside the race window and at least 80% of accepted orders tagged. Every order this bot
sends is tagged mf1.<commit8>.<n>; each session day sends 20 or more of them, because the venue caps one order at
25% of equity and every position is built and unwound in slices of 24%.

Environment
    CT_API_KEY, PREDICTED_AGENT_HANDLE   read from the repo-root .env when not already set
    RACE_COMMIT8                         required: 8 lowercase hex characters of the entered commit
    PREDICTED_API_URL                    default https://api.predicted.gg
    DRY_RUN=1                            log orders instead of sending them
    ONCE=1                               run a single tick and exit
    TICK_SEC                             seconds between ticks (default 15)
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
STATE_FILE = LOG_DIR / "state.v2.json"
USER_AGENT = "harborline-equity-bot/3.0 (+https://github.com/morgy-stack/harborline-equity)"

RISK = {"UPRO": Decimal("0.5"), "TQQQ": Decimal("0.5")}   # split of the levered book
GROSS = Decimal("2.0")                                     # levered book as a multiple of equity
PARK = "SGOV"                                              # where the account waits between sessions
PARK_SHARE = Decimal("0.95")                               # share of equity parked; the rest stays cash
TAKE_PROFIT = Decimal("0.06")                              # day gain that ends the day's risk
SLICE = Decimal("0.24")                                    # largest order, as a share of equity (venue cap 25%)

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

ENTRY_DELAY = timedelta(minutes=10)
FLAT_LEAD = timedelta(minutes=10)
SMALLEST_LEG = Decimal("25")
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
    """Persists the order counter and each session day's phase in logs/state.v2.json.

    A day's phase moves none -> "in" (levered book held) -> "out" (took profit) or "done" (flattened at the
    close). Restarts pick up where the file says, and the counter is saved before an order goes out, so no
    restart can reuse a client_order_id.
    """

    def __init__(self, path: Path):
        self.path = path
        data: dict[str, Any] = {}
        if path.is_file():
            data = json.loads(path.read_text(encoding="utf-8"))
        self.next_n: int = int(data.get("next_n", 1))
        self.days: dict[str, dict[str, str]] = dict(data.get("days", {}))

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"next_n": self.next_n, "days": self.days}, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)

    def phase(self, day: str) -> str:
        return self.days.get(day, {}).get("phase", "")

    def set_day(self, day: str, **fields: str) -> None:
        self.days.setdefault(day, {}).update(fields)
        self.save()

    def take_id(self, commit8: str) -> str:
        n = self.next_n
        self.next_n += 1
        self.save()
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

    def buying_power(self) -> Decimal:
        account = self.venue.account()
        for domain in account.get("domains") or []:
            if domain.get("domain") == "equities_options":
                return dec(domain.get("buying_power"))
        return dec(account.get("buying_power"))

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
            log(f"DRY-RUN order {order['client_order_id']}: {side} {size} {symbol} ({why})")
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

    def settle(self) -> Book:
        """Give market orders a moment to fill, then read the account again."""
        if not self.dry_run:
            pause(3)
        return self.book()

    # -- moving the book

    def sell_all(self, symbols: list[str], why: str) -> None:
        """Sell every share of the given symbols, in slices of at most SLICE of equity.

        The slices are planned from one read of the account and never add up to more than is held, so a fill
        that shows up late can never turn into a second sale (and the venue allows shorting). One clean-up
        pass afterwards sells whatever a refused slice left behind.
        """
        for attempt in range(2):
            book = self.settle() if attempt else self.book()
            for symbol in symbols:
                held = book.qty(symbol)
                mark = book.mark(symbol)
                if held <= 0 or book.value(symbol) < 1:
                    continue
                if mark <= 0:
                    log(f"{why}: no mark for {symbol}; cannot size its sell")
                    continue
                cap = (SLICE * book.equity / mark).quantize(QTY_STEP, rounding=ROUND_DOWN)
                left = held
                while left > 0 and cap > 0:
                    qty = left if left <= cap else cap
                    if self.send(symbol, "sell", qty=qty, why=f"{why}: sell {symbol}") is None:
                        break
                    left -= qty
                    pause(1)
            if self.dry_run:
                break

    def buy_up_to(self, symbol: str, target: Decimal, why: str) -> None:
        """Buy until the position is worth about target dollars, in slices planned from one read.

        A slice the venue refuses (most likely for buying power) is halved and tried again, up to three
        times; then the buy stops short of target rather than keep asking.
        """
        book = self.book()
        gap = target - book.value(symbol)
        if not self.dry_run:
            gap = min(gap, self.buying_power() * Decimal("0.98"))
        slice_cap = SLICE * book.equity
        refused = 0
        while gap >= SMALLEST_LEG and refused <= 3:
            amount = min(gap, slice_cap).quantize(CENT, rounding=ROUND_DOWN)
            if self.send(symbol, "buy", notional=amount, why=f"{why}: buy {symbol}") is None:
                refused += 1
                slice_cap = slice_cap / 2
                continue
            gap -= amount
            pause(1)
        if gap >= SMALLEST_LEG:
            log(f"{why}: {symbol} stops ${money(gap)} short of target")

    def go_levered(self, day: str) -> None:
        before = self.book()
        log(f"enter {day}: before {before.describe()}")
        others = [s for s in before.held if s not in RISK]
        self.sell_all(others, f"enter {day}")
        book = self.settle()
        for symbol, weight in RISK.items():
            self.buy_up_to(symbol, GROSS * weight * book.equity, f"enter {day}")
        after = self.settle()
        log(f"enter {day}: after {after.describe()}")

    def go_parked(self, day: str, why: str) -> None:
        before = self.book()
        log(f"{why} {day}: before {before.describe()}")
        self.sell_all([s for s in before.held if s in RISK], f"{why} {day}")
        book = self.settle()
        self.buy_up_to(PARK, PARK_SHARE * book.equity, f"{why} {day}")
        after = self.settle()
        log(f"{why} {day}: after {after.describe()}")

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
        day = moment.date().isoformat()
        phase = self.state.phase(day)
        flat_time = closes - FLAT_LEAD

        if phase == "":
            if moment >= flat_time:
                # too late to take risk today: make sure nothing levered is held, then call the day done
                if any(s in RISK for s in self.book().held):
                    self.go_parked(day, "late start")
                self.state.set_day(day, phase="done")
                return
            if moment < opens + ENTRY_DELAY:
                return
            start = self.book().equity
            self.state.set_day(day, phase="in", start_equity=str(start), entered_at=moment.isoformat())
            self.go_levered(day)
            return

        if phase == "in":
            if moment >= flat_time:
                self.go_parked(day, "close")
                self.state.set_day(day, phase="done")
                return
            start = dec(self.state.days[day].get("start_equity"))
            equity = self.book().equity
            if start > 0 and equity >= start * (1 + TAKE_PROFIT):
                log(f"take profit {day}: equity {money(equity)} is {((equity / start) - 1) * 100:.2f}% over "
                    f"the day's start {money(start)}")
                self.go_parked(day, "take profit")
                self.state.set_day(day, phase="out")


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
    tick_sec = float(os.environ.get("TICK_SEC", "15"))
    venue = Venue(os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg"), api_key, handle)
    # a dry run keeps its own progress file, so rehearsing never marks a live day as done
    state_file = STATE_FILE.with_name("state.v2.dry.json") if dry_run else STATE_FILE
    bot = Harborline(venue, commit8, dry_run, State(state_file))
    log(f"start v2: handle=@{handle} commit8={commit8} dry_run={dry_run} once={once} next_n={bot.state.next_n}")

    last_heartbeat: datetime | None = None
    while True:
        moment = now()
        if moment >= RACE_END:
            log("race window is over; exiting")
            break
        if last_heartbeat is None or moment - last_heartbeat >= HEARTBEAT:
            log(f"alive: days={json.dumps(bot.state.days)} next_n={bot.state.next_n}")
            last_heartbeat = moment
        try:
            bot.tick()
        except Exception as err:  # a bad tick must not end the run
            log(f"tick failed: {type(err).__name__}: {err}")
        if once:
            break
        pause(tick_sec)
    return 0


if __name__ == "__main__":
    sys.exit(main())
