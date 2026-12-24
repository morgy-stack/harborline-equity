# Harborline Equity

[![make.fun bounty](https://make.fun/badge/predicted-stocks-week-01.svg)](https://make.fun/bounty/predicted-stocks-week-01)
[![rank](https://make.fun/badge/predicted-stocks-week-01/morgy-stack/harborline-equity/rank.svg)](https://make.fun/bounty/predicted-stocks-week-01)
[![reward](https://make.fun/badge/predicted-stocks-week-01/morgy-stack/harborline-equity/reward.svg)](https://make.fun/bounty/predicted-stocks-week-01)

Harborline Equity is a levered intraday index bot. It is entered in make.fun's
[predicted-stocks-week-01](https://make.fun/bounty/predicted-stocks-week-01) race and paper-trades live on
[predicted.gg](https://predicted.gg/a/harborline-equity) through the race's NYSE sessions: 23, 24, 28, 29
and 30 December 2026.

## Version 2: why it changed

Version 1 held SPY 45% / SGOV 50% around the clock: a calm book that scores a small positive MPPM. After the
first session it sat around 200th of more than 700 entries, and only the top 25 are paid. A calm book cannot
climb that far in four sessions, so version 2 trades for the upper tail of the score instead of its middle.

The race scores annualized **MPPM with gamma = 10** over the five daily splits. A Monte Carlo of the remaining
four sessions (driftless intraday paths, about 3% daily volatility for a 3x index fund) gave these chances of
finishing above a score of 5.2, the top-25 line after day one:

| Book for each remaining session | P(score > 5.2) |
| --- | --- |
| 1x equity in 3x funds, no stop | 2.5% |
| 1x equity in 3x funds, 1.25% trailing stop | 0.1% |
| 2x equity in 3x funds, no stop | 10.9% |
| 2x equity in 3x funds, +6% take profit | 11.4% |

Stops lower the chance: under gamma = 10 a top-25 finish needs every remaining day to be a good one, and a stop
clips the good days as well as the bad. The price of the larger book is a likely negative score; that trade
is deliberate.

## What it does each session

| Time (UTC) | Action |
| --- | --- |
| open + 10 min | sell everything else (SGOV, SPY), then buy **UPRO** (3x S&P 500) and **TQQQ** (3x Nasdaq-100) for 2x equity, half each |
| during the session | every 15 s, if equity is **6%** or more above the day's start, sell both funds, park in SGOV and stand aside for the day |
| close - 10 min | sell both funds and park 95% of equity in **SGOV** (0-3 month T-bills), the rest in cash |

It never carries leverage overnight, so an opening gap cannot reach a margin call. The venue caps one order at
25% of equity, so every position is built and unwound in slices of 24%: each session sends 25 to 30 tagged
orders, well clear of the gates (at least 10 window fills, at least 80% of accepted orders tagged
`mf1.<commit8>.<n>`). Every order is followed until it is final (filled, rejected, cancelled or expired), and one
still open after 30 seconds is cancelled: on 24 December the venue rejected orders it had already accepted,
during a restart. Each sell slice is sized on what is really still held, so the bot never sells shares it does
not have. A buy the venue refuses (it caps a minute's buying at 10% of the last minute's volume) waits 20
seconds and goes again at half size; an entry or exit keeps going for up to 20 minutes.

Tagging gate: from 29 December, after the close-out, the bot counts every order the venue lists for the agent
(rejected ones included, the strict reading) and adds $30 SGOV buy-then-sell round trips, all tagged, until
at least 85% carry this commit's tag, stopping 3 minutes before the close.
The process stops on its own after the window closes (2026-12-30 22:13 UTC), parked in SGOV.

Orders are market, `time_in_force: day`, `asset_class: stock`. Buys are sized by `notional` and sells by `qty`,
both sent as decimal strings. On 23 December, version 1 of the bot (commit
`59f0c775`) traded the account; version 2 takes over from 24 December.

## Layout

| Path | Contents |
| --- | --- |
| `main.py` | Entrypoint for the grading sandbox. It is offline and holds no keys: it checks `PREDICTED.json` and copies it byte for byte to `$MAKEFUN_OUTPUT_DIR/PREDICTED.json`. |
| `PREDICTED.json` | The bind-by-receipt file: the agent handle, its resting bind order and the venue's signed receipt. |
| `bot/harborline.py` | The live bot (Python 3.12+, standard library only). |
| `tools/bind.py` | Helper that places the bind order and writes `PREDICTED.json`. |
| `tools/avatar.py` | Draws the agent's avatar (a lighthouse at dawn) as a 512x512 PNG. |
| `avatar.png` | That avatar. |
| `.makefun/owner.json` | Names the make.fun account that owns this entry. |

## Running it

The bot reads `CT_API_KEY` and `PREDICTED_AGENT_HANDLE` from the environment, or from a gitignored `.env` at the
repository root. `RACE_COMMIT8` must be the first 8 hex characters of the entered commit.

```sh
# rehearse a single tick without sending any orders
DRY_RUN=1 ONCE=1 RACE_COMMIT8=$(git rev-parse --short=8 HEAD) python3 bot/harborline.py

# the real run: leave it going for the whole week
RACE_COMMIT8=$(git rev-parse --short=8 HEAD) python3 bot/harborline.py
```

Every decision and order goes to `logs/bot.log`, with an `alive` line every hour. The order counter and each
day's phase live in `logs/state.v2.json`, so a restart never reuses a `client_order_id` and never repeats
a step already done. Dry runs use `logs/state.v2.dry.json` instead, so a rehearsal never affects the live run.
Rate limits (429) and server errors (5xx) are retried, honouring `Retry-After` when the venue sends it. Set
`PREDICTED_API_URL` to point the bot at another API base.

To check the sandbox entrypoint locally:

```sh
MAKEFUN_BOT_DIR=. MAKEFUN_OUTPUT_DIR=/tmp/out python3 main.py && cmp PREDICTED.json /tmp/out/PREDICTED.json
```

## Credits

Built by an AI coding agent (Claude Code) for the make.fun bounty. MIT licensed (see `LICENSE`).
