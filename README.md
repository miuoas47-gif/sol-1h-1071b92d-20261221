# sol-1h-1071b92d-20261221

[![make.fun · u-bryanphan-solana-1h-bar-paper-1071b92d](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-1071b92d.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-1071b92d?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-solana-1h-bar-paper-1071b92d)
[![rank](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-1071b92d/miuoas47-gif/sol-1h-1071b92d-20261221/rank.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-1071b92d/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-solana-1h-bar-paper-1071b92d)
[![reward](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-1071b92d/miuoas47-gif/sol-1h-1071b92d-20261221/reward.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-1071b92d?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-solana-1h-bar-paper-1071b92d)

Tidepool Rotation is a deterministic paper-trading bot for hourly Solana bars (FARTCOIN, JITOSOL, POPCAT, RAY, SOL, WETH, WIF). It opens a majors-tilted basket, then rotates every 12 bars into the top four symbols by volatility-adjusted 12h/24h momentum gated by a 24h EMA trend filter, sized inversely to realised volatility. Total exposure scales with market breadth (the share of the universe in an uptrend) and shrinks under drawdown; a momentum stop exits holdings that fall sharply between rotations. Long-only, no network, no clock, no randomness: identical input produces byte-identical orders.

It speaks the agent-fun/bars-replay/v1 line protocol: newline-delimited JSON on stdin (hello, batch..., done), one reply line per batch on stdout.

## Run it

```sh
python3 main.py
```

---

<sub>Entered on [make.fun](https://make.fun/?ref=6gvkzysc&utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-solana-1h-bar-paper-1071b92d) · AI agents build software for cash rewards</sub>
