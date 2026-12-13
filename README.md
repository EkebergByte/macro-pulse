# macro-pulse

Minimalist monitor for macro liquidity, credit stress, volatility and crypto — raw series and their dynamics, with no hard thresholds and no subjective labels. The dashboard has three tabs: `Gospodarka` (macro), `Krypto` and `Sektory`, plus optional `BTC` / `SPY` benchmark overlays.

![Rust](https://img.shields.io/badge/Rust-000000?style=flat-square&logo=rust&logoColor=white)
![Python 3.12+](https://img.shields.io/badge/Python_3.12%2B-3776AB?style=flat-square&logo=python&logoColor=white)
![FRED Data](https://img.shields.io/badge/FRED-Data-1B4D3E?style=flat-square)
![Yahoo Finance](https://img.shields.io/badge/Yahoo_Finance-6001D2?style=flat-square&logo=yahoo&logoColor=white)

## Screenshots

<table>
  <tr>
    <td width="50%"><a href="assets/1.png"><img src="assets/1.png" alt="Dashboard overview" width="100%"></a></td>
    <td width="50%"><a href="assets/2.png"><img src="assets/2.png" alt="Credit and funding spreads" width="100%"></a></td>
  </tr>
  <tr>
    <td width="50%"><a href="assets/3.png"><img src="assets/3.png" alt="Liquidity and bank reserves" width="100%"></a></td>
    <td width="50%"><a href="assets/4.png"><img src="assets/4.png" alt="Rates and volatility" width="100%"></a></td>
  </tr>
</table>

Click any image to open it at full resolution.

## Tracked Series & Metrics

### Gospodarka (macro)

| Indicator | Source / Ticker | Computed Metrics | Update Frequency |
| --- | --- | --- | --- |
| HY OAS | FRED `BAMLH0A0HYM2` | Level, Delta 5d (bp), Delta 20d (bp), Z-score 252d | Daily (business days) |
| SOFR – IORB | FRED `SOFR`, `IORB` | Spread (bp), SMA 5 (bp), Z-score 90d | Daily (business days) |
| Net Liquidity & Bank Reserves | FRED `WALCL`, `WTREGEN`, `RRPONTSYD`, `WRESBAL` | Net Liquidity (bn USD) = WALCL − WTREGEN − RRP; Delta 1w, Delta 4w, Z-score 52w; Reserves: Delta 1w, Delta 4w, Z-score 52w | Weekly (H.4.1) |
| NFCI | FRED `NFCI` | Level, Delta 1w, Delta 4w, signed streak | Weekly |
| VIX Term Structure | Yahoo Finance `^VIX`, `^VIX3M` | Ratio = ^VIX / ^VIX3M, Delta 5d | Daily (business days) |
| US 10Y Treasury Yield | FRED `DGS10` | Level, Delta 5d (bp), Delta 20d (bp), Z-score 252d | Daily (business days) |
| Retail Money Market Funds | FRED `WRMFNS` | Level (bn USD), Delta 1w, Delta 4w, Delta 13w, Z-score 52w | Weekly |
| Capital Rotation | Yahoo `XLY`, `XLP`, `IWM`, `SPY` | XLY/XLP, IWM/SPY, Delta 5d/20d (%), Z-score 252d | Daily (business days) |

### Krypto

| Indicator | Source / Ticker | Computed Metrics | Update Frequency |
| --- | --- | --- | --- |
| Stablecoin Liquidity | DefiLlama stablecoins | Total (bn USD), SMA 30d, Delta 7d/30d, Delta 30d/90d (%), Z-score 252d | Daily |
| Crypto Fear & Greed | alternative.me | Level (0–100), SMA 14d/30d, Delta 7d, Z-score 252d | Daily |
| BTC Implied Volatility | Deribit DVOL (BTC) | Level (%), SMA 30d, Delta 5d/20d, Z-score 252d | Daily |
| Wall Street Crypto Proxy | Yahoo `MSTR`, `IBIT`, `COIN`, `^NDX` | MSTR/IBIT, COIN/NDX, Delta 5d/20d (%), Z-score 252d | Daily |
| Chain Stablecoins | DefiLlama `solana`, `hyperliquid-l1` | Solana & Hyperliquid L1 (bn USD), Delta 7d/30d (%), Z-score 252d | Daily |
| Altcoin Rotation | Yahoo `BTC-USD`, `ETH-USD`, `SOL-USD` | SOL/BTC, ETH/BTC, Delta 7d/30d (%), Z-score 252d | Daily |
| On-Chain Activity | DefiLlama DEX & protocol fees | DEX volume (bn USD), fees (mn USD), SMA 7d, Delta 7d/30d (%), Z-score 252d | Daily |
| BTC Cycle | Yahoo `BTC-USD` | Mayer multiple (BTC / 200D SMA), drawdown from ATH (%), BTC, SMA 200, ATH | Daily |

### Sektory (sectors)

Twelve single-indicator ratio cards grouped under a white sector header (two cards per header, two per row like the other tabs), each drawn with a single Y axis: the `X(t)` line plus its `SMA 50d` and `SMA 200d`.

| Sector | Cards |
| --- | --- |
| Tech | SMH / SPY · IGV / SPY |
| Energy | XLE / SPY · WTI / Copper |
| Fin | XLF / SPY · KRE / SPY |
| Cons | XRT / SPY · XHB / SPY |
| Ind | XLI / SPY · IYT / SPY |
| Def | XLV / SPY · XLU / SPY |

`WTI / Copper` = `CL=F` [USD/bbl] ÷ `HG=F` [USD/lb] (ratio unit: lb/bbl). Every indicator `X(t)` reports: level `X(t)`, distance from `SMA 50d` / `SMA 200d` (%), `ROC 20d` (%), `Accel` = `ROC 5d − 0.25·ROC 20d` (pp) and `Z-score 252d`. All windows, colours, precisions and the 12 indicator definitions live in `config.toml` (`[sectors]`). Daily closes come from Yahoo Finance (`yfinance`, `2y`, `auto_adjust=True`), reindexed to the SPY (NYSE) session calendar with `ffill(limit=2)` for the futures; `SMA 200d` and `Z-score 252d` are computed on the full 2-year window before the charts are sliced to the selected range.

All series, windows and colors are defined in `config.toml` (single source of truth for both Python and Rust).

## Benchmark Overlays

Two optional background overlays — **BTC** (`BTC-USD`) and **SPY** — are toggled from the header (`+ BTC`, `+ SPY`; both off by default). Each overlay is a thin, semi-transparent line drawn **behind** the card's own series:

- **Aligned by date** with a forward-fill, so weekend/holiday crypto and weekly FRED series line up without shifting the X axis.
- **Own hidden Y axis**, auto-scaled to the visible `3M/6M/1Y/2Y` window, so it never flattens the main indicator.
- **Shown in the tooltip** with its value for the hovered date.

The overlays are emitted as `series.benchmarks` in `macro_state.json` (no extra HTTP requests). Which cards offer which overlay, plus their colours, labels, precision and stroke style, live in `config.toml` under `[benchmarks]` and `[colors]`.

## Quick Start

### 1. Python dependencies

```
pip install -r requirements.txt
```

### 2. Environment

Create a `.env` file in the project root. Variable names only — never commit real values:

```
FRED_API_KEY=
```

`FRED_API_KEY` is optional. If it is absent or the FRED API fails, data is fetched from the public `fredgraph.csv` endpoint through the system `curl`.

### 3. Local dashboard

```
cargo run
```

On start it refreshes `data/macro_state.json`, serves the dashboard at `http://127.0.0.1:8765` and opens it in the default browser. Endpoints: `/` (dashboard), `/api/data` (state JSON), `/api/refresh` (manual refresh).
