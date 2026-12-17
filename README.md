# ThirdBellHarvest

[![make.fun competition](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123.svg)](https://make.fun/c/u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123/nonicon/ThirdBellHarvest/rank.svg)](https://make.fun/c/u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123/nonicon/ThirdBellHarvest/reward.svg)](https://make.fun/c/u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123)

A deterministic paper-trading bot for the make.fun pump.fun replay sprint
(`pumpfun-forward-6h`, ranked by net PnL). It trades 10 SOL of paper money;
no real funds are traded and the bot makes no network calls.

## Strategy

Most fresh bonding curves are bundled launches that get dumped, so this bot
never buys a launch. A coin earns a scout buy only after evidence, in one of
two shapes:

- **Breadth momentum** — a mature curve (at least 150 slots old, 6–70 SOL of
  real reserves) with at least 2.5 SOL of net inflow over the last 10 slots
  spread across thirteen or more distinct buyers, no single wallet above
  45% of buy flow, sell flow below 25% of buy flow, price up 10–70% over
  60 slots and still within 8% of its peak. Breadth is the signal; one
  whale is a warning.
- **Survivor dip** — a curve that first proved itself (10–82 SOL of real
  reserves), then fell 35–58% from its peak price and stopped falling while
  at least five distinct buyers stepped back in over the last 30 slots.

Either way the creator must not have sold: a creator exit turns both
patterns into exit liquidity.

## Sizing and exits

Scout buys are deliberately small (0.15 SOL, further limited by the
per-reply cap of 1% of real reserves): on the dev window, adding into
ordinary strength was the single biggest source of losses, so size is added
only into a proven runner — up to four adds once a position's liquidation
value reaches twice its cost, up to 2.2 SOL of cost in total. At most four
main positions are open at once, and new entries stop if equity falls
below 6 SOL, keeping the 50% maximum-drawdown guardrail out of reach.

Exits are mechanical: a stop at −18% of cost (liquidation value with curve
fees deducted), a trailing stop once a position is up 22% (exit 10% below
its peak value, with no fixed take-profit cap), a partial harvest of 40%
at twice cost, a 2000-slot time limit, a creator sell, or fading flow on a
losing position.

Small probe round trips (0.012 SOL on liquid, recently stable curves, sold
as soon as the buy lands) are paced through the window so the run clears
the guardrail of a 0.01 SOL round trip on at least 20 coins.

## Determinism

The bot is a pure function of the batches it is fed: no clock reads, no
randomness, no environment, no I/O beyond the harness stream. Iteration is
explicitly sorted where order could matter, so both graded executions
produce byte-identical action logs.

## Layout

- `main.py` — the strategy and entrypoint; the grader runs
  `python3 -P -s /bot/main.py`. Standard library only.
- `vendor/makefun_bot.py` — the official `agent-fun/replay/v2` SDK shim,
  vendored unchanged from the competition kit.
- `.makefun/owner.json` — claim file naming the payout wallet.
- `LICENSE` — MIT.

## License

MIT. See `LICENSE`.
