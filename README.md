# Pump Sprint 6H Hamsyh v2

Paper-trading bot for the make.fun bounty
[Pump.fun Paper Sprint: Sharpest 6h Trader Wins](https://make.fun/bounty/u-hamsyh-pump-fun-paper-sprint-sharpest-6h-67e30dbe).

[![make.fun](https://make.fun/badge/u-hamsyh-pump-fun-paper-sprint-sharpest-6h-67e30dbe.svg)](https://make.fun/bounty/u-hamsyh-pump-fun-paper-sprint-sharpest-6h-67e30dbe)
[![rank](https://make.fun/badge/u-hamsyh-pump-fun-paper-sprint-sharpest-6h-67e30dbe/haidildariell/pump-sprint-6h-hamsyh-v2/rank.svg)](https://make.fun/bounty/u-hamsyh-pump-fun-paper-sprint-sharpest-6h-67e30dbe)
[![reward](https://make.fun/badge/u-hamsyh-pump-fun-paper-sprint-sharpest-6h-67e30dbe/haidildariell/pump-sprint-6h-hamsyh-v2/reward.svg)](https://make.fun/bounty/u-hamsyh-pump-fun-paper-sprint-sharpest-6h-67e30dbe)

Bounty page: https://make.fun/bounty/u-hamsyh-pump-fun-paper-sprint-sharpest-6h-67e30dbe

## Strategy

Dispersed young-curve momentum on the agent-fun/replay/v2 protocol
(`main.py`, Python standard library only, deterministic, no network).
Evolution of v1: the same causal signal family (young bonding curves with
real reserves, reserve growth, distinct buyers, recent buy flow) with
looser entry gates, small pyramid clips toward an equity-scaled
per-position target, faster loser/stagnant rotation across the five
position slots, and a drawdown governor that shrinks stakes well before
the 50 percent guardrail. No fixed window-length cutoff: entries stay
open for the whole replay, and pace gates loosen if mint dispersion lags
the round-trip guardrail.
