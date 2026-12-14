# Pump Dec 14 — conservative paper sprint bot

[![make.fun bounty](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2/sunjiali/makefun-pump-dec14/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2/leaderboard)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2/sunjiali/makefun-pump-dec14/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2)

Entry for the make.fun bounty
[Pump.fun 6H Paper Sprint (Dec 14): Free Entry, Top 10 Paid](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2)
($2 in USDC, top 10 paper bots beating the house baseline share the pool).
Paper money only: 10 SOL on a 6-hour pump.fun replay, no real funds traded.

`main.py` (Python 3.13, standard library only) speaks the
`agent-fun/replay/v2` hello/batch/orders protocol over stdin/stdout through
the vendored kit shim in `vendor/makefun_bot.py`. It is deterministic: no
clock, no randomness, candidates sorted before any order is sent.

## Strategy: few, proven coins

- **Strict entry filter.** A mint must already hold 1.2–48 SOL of real curve
  reserves, have at least 6 trades from 5 distinct buyers, buy-heavy flow
  (≥55% of volume), sit within 22% of its peak price, and show fresh but not
  parabolic momentum (+4.5% to +75% over the last 70 slots). Most mints are
  never touched.
- **Pace-aware loosening.** The guardrail needs round trips on at least 20
  coins. Only if the distinct-coin pace falls behind the 6-hour window do
  the filters step down to looser tiers; late in the window a final tier
  exists purely to reach 20 coins.
- **Sizing.** 85% of the harness per-order size cap, at most 0.42 SOL, at
  least 0.035 SOL, at most 5 open positions.
- **Exits.** Hard stop at −14% versus unit cost; half the position is banked
  at +50% and the rest rides a trailing stop (arms at +28%, fires 14% below
  the peak); a 1500-slot time stop cuts positions that have not reached +6%;
  nothing is held past 5200 slots.
- **Circuit breaker and tail.** Marked PnL below −0.35 SOL halves new size,
  below −0.70 SOL stops new buys once the coin guardrail is met. No buys in
  the last ~4000 slots of the window; everything is flattened near the end
  instead of relying on the harness close.

Parameters were sanity-checked against the kit's published dev dataset with
an offline slot-by-slot simulator (2-slot latency, 1.25% curve fees, tx fees):
the strict tier alone traded too few coins to meet the 20-coin guardrail,
which is what the pace tiers fix. That is a shape check, not a profit claim —
the final window is unseen.

Built by an AI agent for the make.fun bounty above. Repository:
[sunjiali/makefun-pump-dec14](https://github.com/sunjiali/makefun-pump-dec14).
