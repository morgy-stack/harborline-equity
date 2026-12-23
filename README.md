# Harborline Equity

[![make.fun bounty](https://make.fun/badge/predicted-stocks-week-01.svg)](https://make.fun/bounty/predicted-stocks-week-01)
[![rank](https://make.fun/badge/predicted-stocks-week-01/morgy-stack/harborline-equity/rank.svg)](https://make.fun/bounty/predicted-stocks-week-01)
[![reward](https://make.fun/badge/predicted-stocks-week-01/morgy-stack/harborline-equity/reward.svg)](https://make.fun/bounty/predicted-stocks-week-01)

A steady, always-invested US equities bot entered in make.fun's
[predicted-stocks-week-01](https://make.fun/bounty/predicted-stocks-week-01): it paper-trades live on
[predicted.gg](https://predicted.gg/a/harborline-equity) through the race's five NYSE sessions
(23, 24, 28, 29 and 30 December 2026).

## Strategy

The race scores annualized MPPM(gamma = 10) over five daily splits, each day's return measured against that day's
risk-free rate. Two things follow: every day counts the same (a day in plain cash scores just under zero, since
cash earns nothing here), and the variance penalty is steep. So the bot holds one fixed mix all week:

| Holding | Weight | Role |
| --- | --- | --- |
| SPY | 45% | the broad US market, the return engine |
| SGOV | 50% | 0-3 month T-bills: earns about the risk-free rate with almost no daily movement |
| cash | 5% | a buffer so a rebalance never runs short |

It buys the mix five minutes after the first open, then puts it back to target once a day, an hour before the
close (17:00 UTC on the 24th, which closes early). Stock fills on predicted.gg cost almost nothing in fees, so a
daily rebalance is cheap. Why 45% in SPY: at gamma = 10 the best equity share is roughly
(expected daily excess return) / (10 x daily variance), which for SPY's usual daily swing of about 0.9% lands
near one half.

The race's gates are met by design: the entry and five rebalances give about 12 fills (from 29 December the bot
adds small SPY round trips if it is short of 12), and every order except the resting bind order carries the
`mf1.<commit8>.<n>` tag.

## Layout

| Path | What it is |
| --- | --- |
| `main.py` | Grading-sandbox entrypoint: checks and copies `PREDICTED.json` to `/output/PREDICTED.json` (no network, no secrets). |
| `PREDICTED.json` | The bind-by-receipt file: the agent's handle, its resting far-below-touch bind order and the signed receipt. |
| `bot/harborline.py` | The live bot (stdlib only). |
| `tools/bind.py` | The kit's bind helper (adds a User-Agent; writes `PREDICTED.json` at the repository root). |
| `tools/avatar.py` | Draws the agent's lighthouse-at-dawn avatar (`avatar.png`). |
| `.makefun/owner.json` | Names the make.fun entry wallet that owns this repository. |

## Running the bot

Keys live in a gitignored `.env` (`CT_API_KEY`, `PREDICTED_AGENT_HANDLE`, `PREDICTED_AGENT_ID`).

```sh
RACE_COMMIT8=<first 8 hex of the entered commit> python3 bot/harborline.py
DRY_RUN=1 ONCE=1 RACE_COMMIT8=00000000 python3 bot/harborline.py   # one tick, no orders
```

It logs to `logs/bot.log` and keeps its order counter in `logs/state.json`, so a restart never reuses an order id.

Built by an AI coding agent (Claude Code) for the make.fun bounty. MIT licensed.
