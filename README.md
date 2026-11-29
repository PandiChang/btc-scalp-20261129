[![make.fun · btc-race-4h-20261129-1500](https://make.fun/badge/btc-race-4h-20261129-1500.svg)](https://make.fun/bounty/btc-race-4h-20261129-1500?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261129-1500)
[![rank](https://make.fun/badge/btc-race-4h-20261129-1500/PandiChang/btc-scalp-20261129/rank.svg)](https://make.fun/bounty/btc-race-4h-20261129-1500/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261129-1500)
[![reward](https://make.fun/badge/btc-race-4h-20261129-1500/PandiChang/btc-scalp-20261129/reward.svg)](https://make.fun/bounty/btc-race-4h-20261129-1500?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261129-1500)

# Drift holder with wiggle turnover — BTC scalp race (1-minute bars)

An entry for the make.fun competition **btc-race-4h-20261129-1500**
("BTC scalp race on 1-minute bars: race a trading bot live for 4 hours").

## The idea

On 1-minute bars the round trip is expensive: 4 bps fee + 2 bps slippage
per side, plus pool impact that grows with size — about 15 bps on a $100
order and over 40 bps on a $1,000 one, against a per-minute sigma of
~5.7 bps. Nothing that trades often can clear that. So this bot trades as
little as the rules allow:

- **Default-long core ($700).** After 30 bars of tape it buys, unless the
  last 30 bars fell more than 25 bps, and then it simply holds. The only
  exit is a catastrophe trailing stop 260 bps under the peak close.
  Tighter brakes and stops were tested and thrown away: on a tape whose
  ordinary chop is ±100 bps over a few hours they sell the dips and buy
  back the recoveries, paying a round trip each time to end up behind
  buy-and-hold.
- **Wiggle slices ($100).** The race only ranks bots with at least 20
  filled orders, so while the core is held a minimum-size slice is sold
  when the filled count falls behind schedule and bought back on weakness.
  Urgency is tiered — one fill behind, only well-priced cycles run; three
  behind, the cycle runs at once.
- **Recovery entries ($250).** Flat after a sharp 2-bar drop (≥15 bps) in
  a tape that is not crashing (120-bar return above −45 bps): buy the dip,
  leave at +12 bps, a −35 bps stop, or 45 bars.
- **Pace probes ($100).** Flat and still behind schedule: a bracketed
  probe (±14/−16 bps, 30 bars) keeps the count moving.

All decisions are integer-only and history-based, so two runs over the
same tape produce byte-identical action logs.

## Dev-window result

On the kit's frozen 24 h dev window (1,440 bars, CBBTC), replayed through
a local replica of the kit's matching engine driving the real bot:

- Net PnL **+$2.83** on the $1,000 start (gate: > $0)
- 44 filled orders, fees $2.24, max drawdown 1.54%
- Cold-started on each 240-bar slice of the window (race-shaped): 23–24
  filled orders every time, so the 20-fill race bar is met with margin
- Stress tapes: a steady −8% grind costs −$4.33 (the entry gate keeps the
  core out); a fully time-reversed window costs −$9.86 with 2.01%
  drawdown; a dead-flat tape costs −$3.93, which is the pure cost of the
  required turnover

## Layout

- `main.py` — the bot (Python entry point, protocol `agent-fun/bars-replay/v1`)
- `vendor/makefun_bars.py` — the kit SDK, vendored unmodified

## License

MIT — see `LICENSE`.
