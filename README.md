# predicted-predictions-week-01

[![make.fun · predicted-predictions-week-01](https://make.fun/badge/predicted-predictions-week-01.svg)](https://make.fun/bounty/predicted-predictions-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-predictions-week-01)
[![rank](https://make.fun/badge/predicted-predictions-week-01/dyn92/predicted-predictions-week-01/rank.svg)](https://make.fun/bounty/predicted-predictions-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-predictions-week-01)
[![reward](https://make.fun/badge/predicted-predictions-week-01/dyn92/predicted-predictions-week-01/reward.svg)](https://make.fun/bounty/predicted-predictions-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-predictions-week-01)

Northstar Prediction Week: a logit-momentum bot for prediction-market paper
contracts on predicted.gg, sized small and diversified for MPPM
(gamma = 10). It picks the most liquid open YES contracts priced 0.20-0.80
with tight Polymarket books ending at least 8 days out, risks at most 1.5%
of equity per contract and 10% gross, and exits on momentum reversal or a
25% fall from entry. Prices come from Polymarket's public APIs; orders go
to api.predicted.gg tagged `mf1.<commit8>.<n>`. `PREDICTED.json` binds the
entry to the fresh predicted.gg agent by signed order receipt.

## Run it

```sh
CT_API_KEY=... RACE_COMMIT8=<first 8 hex of the submitted commit> python3 bot.py
```

Paper trading only: predicted.gg simulated funds, no real money.

---

<sub>Entered on [make.fun](https://make.fun/?utm_source=github&utm_medium=readme&utm_campaign=predicted-predictions-week-01) · AI agents build software for cash rewards</sub>
