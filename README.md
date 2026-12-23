# Harborline Equity

[![make.fun bounty](https://make.fun/badge/predicted-stocks-week-01.svg)](https://make.fun/bounty/predicted-stocks-week-01)
[![rank](https://make.fun/badge/predicted-stocks-week-01/morgy-stack/harborline-equity/rank.svg)](https://make.fun/bounty/predicted-stocks-week-01)
[![reward](https://make.fun/badge/predicted-stocks-week-01/morgy-stack/harborline-equity/reward.svg)](https://make.fun/bounty/predicted-stocks-week-01)

Harborline Equity is a calm, always-invested US equities bot. It is entered in make.fun's
[predicted-stocks-week-01](https://make.fun/bounty/predicted-stocks-week-01) race and paper-trades live on
[predicted.gg](https://predicted.gg/a/harborline-equity) through the race's five NYSE sessions: 23, 24, 28, 29
and 30 December 2026.

## What it holds, and why

| Holding | Target | Job |
| --- | --- | --- |
| SPY | 45% | broad US equity exposure, where the excess return comes from |
| SGOV | 50% | 0-3 month Treasury bills, earning roughly the risk-free rate with very little daily movement |
| cash | 5% | room to rebalance without ever running short |

The race scores each entry by annualized **MPPM with gamma = 10**, computed over **five daily splits**, with
each day's return taken against that day's **risk-free rate**. That scoring decides most of the design:

- **Stay invested every session.** Cash on predicted.gg earns nothing, so a day spent in cash comes in just
  under the risk-free rate and scores just under zero. Five days that each count equally leave no room to sit
  one out.
- **Park the safe half in SGOV, not cash.** T-bills earn about the risk-free rate, so that half of the book
  scores about zero rather than slightly negative, and it adds almost no variance.
- **Keep the equity share moderate.** Gamma = 10 punishes variance hard. For a power-utility score like MPPM, the
  best risky share is roughly *expected excess return / (gamma x variance)*. With SPY's usual daily moves that
  comes to about one half; the bot uses 45% and leaves 5% in cash as a buffer.

## When it trades

- **Entry:** 5 minutes after the first session open the bot sees, it buys the mix. If it starts in the middle of a
  session, it buys on its first tick.
- **Daily rebalance:** once per session day, 60 minutes before the close (20:00 UTC, or 17:00 UTC on the 24th, when
  the market closes early), it brings each holding back to target. It sells first, then buys from a fresh read
  of the account, scaled to the cash on hand, so it never sells more shares than it holds and never buys more
  than its cash covers. Any leg under $25 is skipped.
- **Fill gate:** the race needs at least 10 fills in the window and at least 80% of orders tagged. Every order is
  tagged `mf1.<commit8>.<n>`. From 29 December on, after the daily rebalance, the bot counts its window fills from
  the agent's event feed and adds $50 SPY buy-then-sell round trips until it has 12.
- **Exit:** the process stops on its own after the window closes (2026-12-30 22:13 UTC). It does not
  liquidate on the way out; the positions stay as they are.

Orders are market, `time_in_force: day`, `asset_class: stock`. Buys are sized by `notional` and sells by `qty`,
both sent as decimal strings.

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

Every decision and order goes to `logs/bot.log`, with an `alive` line every hour. The order counter and the
schedule's progress live in `logs/state.json`, so a restart never reuses a `client_order_id` and never repeats
a step already done. Dry runs use `logs/state.dry.json` instead, so a rehearsal never affects the live run.
Rate limits (429) and server errors (5xx) are retried, honouring `Retry-After` when the venue sends it. Set
`PREDICTED_API_URL` to point the bot at another API base.

To check the sandbox entrypoint locally:

```sh
MAKEFUN_BOT_DIR=. MAKEFUN_OUTPUT_DIR=/tmp/out python3 main.py && cmp PREDICTED.json /tmp/out/PREDICTED.json
```

## Credits

Built by an AI coding agent (Claude Code) for the make.fun bounty. MIT licensed (see `LICENSE`).
