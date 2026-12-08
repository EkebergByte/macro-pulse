#!/usr/bin/env python3
"""macro-pulse — fetch macro liquidity / risk series into data/macro_state.json.

FRED data comes from the official JSON API (api.stlouisfed.org) when a
``FRED_API_KEY`` is available, otherwise it falls back to the system ``curl``
binary hitting fredgraph.csv (the FRED WAF tarpits Python ``requests``/``urllib3``
by TLS fingerprint but lets native curl through). VIX term structure comes from
yfinance. Every window, series id, chart range and color lives in config.toml.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import subprocess
import sys
import time
import tomllib
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import requests
import yfinance as yf
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
CONFIG_PATH = ROOT / "config.toml"
DATA_DIR = ROOT / "data"
STATE_PATH = DATA_DIR / "macro_state.json"

FRED_CSV = "https://fred.stlouisfed.org/graph/fredgraph.csv?id={sid}"
FRED_API = ("https://api.stlouisfed.org/fred/series/observations"
            "?series_id={sid}&api_key={key}&file_type=json")
USER_AGENT = "Mozilla/5.0 (compatible; macro-pulse/1.0)"


def load_config() -> dict:
    with open(CONFIG_PATH, "rb") as fh:
        return tomllib.load(fh)


def parse_fred_csv(text: str, sid: str) -> pd.Series:
    df = pd.read_csv(io.StringIO(text), na_values=["."])
    if df.shape[1] < 2:
        raise ValueError(f"unexpected FRED payload for {sid}")
    df = df.iloc[:, [0, -1]]
    df.columns = ["date", "value"]
    df["date"] = pd.to_datetime(df["date"], errors="coerce")
    df["value"] = pd.to_numeric(df["value"], errors="coerce")
    series = (df.dropna()
                .drop_duplicates("date")
                .sort_values("date")
                .set_index("date")["value"])
    if series.empty:
        raise ValueError(f"empty FRED series {sid}")
    return series


def fetch_fred_curl(sid: str) -> pd.Series:
    url = FRED_CSV.format(sid=sid)
    proc = subprocess.run(
        ["curl", "-sSL", "--max-time", "20", "--retry", "2",
         "-H", f"User-Agent: {USER_AGENT}", url],
        capture_output=True, text=True, check=True,
    )
    return parse_fred_csv(proc.stdout, sid)


def fetch_fred_api(sid: str, key: str) -> pd.Series:
    resp = requests.get(FRED_API.format(sid=sid, key=key), timeout=20,
                        headers={"User-Agent": USER_AGENT})
    resp.raise_for_status()
    df = pd.DataFrame(resp.json().get("observations", []))
    if df.empty:
        raise ValueError(f"empty FRED API series {sid}")
    df["date"] = pd.to_datetime(df["date"], errors="coerce")
    df["value"] = pd.to_numeric(df["value"], errors="coerce")
    series = df.dropna().sort_values("date").set_index("date")["value"]
    if series.empty:
        raise ValueError(f"empty FRED API series {sid}")
    return series


def fetch_fred(sid: str, api_key: str | None) -> pd.Series:
    if api_key:
        try:
            series = fetch_fred_api(sid, api_key)
        except Exception as exc:  # noqa: BLE001 - fall back to the CSV endpoint
            print(f"[warn] FRED API failed for {sid} ({exc}); falling back to curl",
                  file=sys.stderr)
            series = fetch_fred_curl(sid)
    else:
        series = fetch_fred_curl(sid)
    time.sleep(0.2)  # be polite to the endpoints
    return series


def fetch_vix(sid: str, sid3m: str, history_days: int) -> pd.DataFrame:
    period = "2y" if history_days <= 730 else "5y"
    data = yf.download([sid, sid3m], period=period, interval="1d",
                       progress=False, auto_adjust=False, threads=False)
    if data is None or data.empty:
        raise RuntimeError("yfinance returned no VIX data")
    close = data["Close"]
    frame = pd.DataFrame({"vix": close[sid], "vix3m": close[sid3m]}).dropna()
    if frame.index.tz is not None:
        frame.index = frame.index.tz_localize(None)
    frame.index = pd.to_datetime(frame.index)
    return frame


def fetch_yf_close(tickers: list[str], history_days: int) -> pd.DataFrame:
    # auto_adjust=True keeps dividend/split jumps out of ETF and index ratios.
    period = "3y" if history_days <= 730 else "5y"
    data = yf.download(tickers, period=period, interval="1d",
                       progress=False, auto_adjust=True, threads=False)
    if data is None or data.empty:
        raise RuntimeError(f"yfinance returned no data for {tickers}")
    close = data["Close"].dropna()  # one common, fully synchronized frame
    if close.index.tz is not None:
        close.index = close.index.tz_localize(None)
    close.index = pd.to_datetime(close.index)
    return close


def fetch_rotation(xly: str, xlp: str, iwm: str, spy: str,
                   history_days: int) -> pd.DataFrame:
    close = fetch_yf_close([xly, xlp, iwm, spy], history_days)
    return pd.DataFrame({"xly_xlp": close[xly] / close[xlp],
                         "iwm_spy": close[iwm] / close[spy]})


def fetch_stablecoins(url: str) -> pd.Series:
    resp = requests.get(url, timeout=20, headers={"User-Agent": USER_AGENT})
    resp.raise_for_status()
    index, values = [], []
    for item in resp.json():  # oldest -> newest
        index.append(pd.to_datetime(int(item["date"]), unit="s").normalize())
        total = sum(float(v) for v in item.get("totalCirculatingUSD", {}).values())
        values.append(total / 1e9)  # USD -> billion
    series = pd.Series(values, index=pd.DatetimeIndex(index, name="date"))
    series = series.groupby(level=0).last().sort_index()
    if series.empty:
        raise ValueError("empty stablecoin series")
    time.sleep(0.25)  # be polite to the endpoint
    return series


def fetch_fng(url: str) -> pd.Series:
    resp = requests.get(url, timeout=20, headers={"User-Agent": USER_AGENT})
    resp.raise_for_status()
    index, values = [], []
    for item in resp.json()["data"]:  # newest -> oldest
        index.append(pd.to_datetime(int(item["timestamp"]), unit="s").normalize())
        values.append(float(item["value"]))
    series = pd.Series(values, index=pd.DatetimeIndex(index, name="date"))
    series = series.groupby(level=0).last().sort_index()
    if series.empty:
        raise ValueError("empty fear & greed series")
    time.sleep(0.25)  # be polite to the endpoint
    return series


def fetch_deribit_dvol(url: str, currency: str, history_days: int) -> pd.Series:
    end_ms = int(time.time() * 1000)
    start_ms = end_ms - (history_days + 40) * 86400 * 1000
    index, values = [], []
    while True:  # Deribit caps a reply at 1000 candles; paginate if needed
        resp = requests.get(url, timeout=20, headers={"User-Agent": USER_AGENT},
                            params={"currency": currency,
                                    "start_timestamp": start_ms,
                                    "end_timestamp": end_ms,
                                    "resolution": "1D"})
        resp.raise_for_status()
        result = resp.json()["result"]
        for candle in result["data"]:  # [ts_ms, open, high, low, close]
            index.append(pd.to_datetime(int(candle[0]), unit="ms").normalize())
            values.append(float(candle[4]))
        continuation = result.get("continuation")
        if not continuation:
            break
        start_ms = int(continuation)
        time.sleep(0.25)  # be polite to the endpoint
    series = pd.Series(values, index=pd.DatetimeIndex(index, name="date"))
    series = series.groupby(level=0).last().sort_index()
    if series.empty:
        raise ValueError("empty DVOL series")
    time.sleep(0.25)  # be polite to the endpoint
    return series


def fetch_ws_crypto(mstr: str, ibit: str, coin: str, ndx: str,
                    history_days: int) -> pd.DataFrame:
    close = fetch_yf_close([mstr, ibit, coin, ndx], history_days)
    return pd.DataFrame({"mstr_ibit": close[mstr] / close[ibit],
                         "coin_ndx": close[coin] / close[ndx]})


def fetch_alt_rotation(btc: str, eth: str, sol: str,
                       history_days: int) -> pd.DataFrame:
    # Raw closes: card K6 derives SOL/BTC & ETH/BTC, card K8 reuses BTC.
    close = fetch_yf_close([btc, eth, sol], history_days)
    return pd.DataFrame({"btc": close[btc], "eth": close[eth],
                         "sol": close[sol]})


def fetch_llama_chart(url: str, scale: float) -> pd.Series:
    resp = requests.get(url, timeout=25, headers={"User-Agent": USER_AGENT})
    resp.raise_for_status()
    index, values = [], []
    for ts, value in resp.json().get("totalDataChart", []):  # [ts, value]
        index.append(pd.to_datetime(int(ts), unit="s").normalize())
        values.append(float(value) / scale)
    series = pd.Series(values, index=pd.DatetimeIndex(index, name="date"))
    series = series.groupby(level=0).last().sort_index()
    if series.empty:
        raise ValueError("empty llama chart series")
    time.sleep(0.3)  # be polite to the endpoint
    return series


def rolling_zscore(series: pd.Series, window: int) -> float | None:
    clean = series.dropna()
    if len(clean) < 2:
        return None
    win = clean.iloc[-window:]
    sd = float(win.std(ddof=0))
    if sd == 0.0 or np.isnan(sd):
        return None
    return float((clean.iloc[-1] - win.mean()) / sd)


def last_value(series: pd.Series) -> float | None:
    clean = series.dropna()
    return float(clean.iloc[-1]) if len(clean) else None


def last_point(series: pd.Series) -> tuple[float | None, str | None]:
    clean = series.dropna()
    if clean.empty:
        return None, None
    return float(clean.iloc[-1]), clean.index[-1].strftime("%Y-%m-%d")


def streak(series: pd.Series) -> int:
    diffs = series.dropna().diff(1).dropna().to_numpy()
    if len(diffs) == 0 or diffs[-1] == 0:
        return 0
    sign = 1 if diffs[-1] > 0 else -1
    count = 0
    for value in reversed(diffs):
        if value == 0 or (value > 0) != (sign > 0):
            break
        count += 1
    return sign * count


def frame_json(frame: pd.DataFrame, cutoff: pd.Timestamp) -> dict:
    frame = frame[frame.index >= cutoff]
    out = {"dates": [d.strftime("%Y-%m-%d") for d in frame.index]}
    for col in frame.columns:
        out[col] = [None if pd.isna(v) else round(float(v), 6)
                    for v in frame[col].to_numpy()]
    return out


def build_state(cfg: dict, api_key: str | None) -> dict:
    fred = cfg["fred"]
    win = cfg["windows"]
    yahoo = cfg["yahoo"]
    crypto = cfg["crypto"]
    hist = int(win["history_days"])

    hy = fetch_fred(fred["hy_oas"], api_key)
    sofr = fetch_fred(fred["sofr"], api_key)
    iorb = fetch_fred(fred["iorb"], api_key)
    walcl = fetch_fred(fred["walcl"], api_key) / 1000.0       # million -> billion
    wtregon = fetch_fred(fred["wtregon"], api_key) / 1000.0   # million -> billion
    rrp = fetch_fred(fred["rrp"], api_key)                    # already billion
    wresbal = fetch_fred(fred["wresbal"], api_key) / 1000.0   # million -> billion
    nfci = fetch_fred(fred["nfci"], api_key)
    dgs10 = fetch_fred(fred["dgs10"], api_key)
    mmf = fetch_fred(fred["mmf"], api_key)                    # already billion
    vix_df = fetch_vix(yahoo["vix"], yahoo["vix3m"], hist)
    rotation = fetch_rotation(yahoo["xly"], yahoo["xlp"], yahoo["iwm"],
                              yahoo["spy"], hist)
    sc = fetch_stablecoins(crypto["stablecoins_url"])
    fng = fetch_fng(crypto["fng_url"])
    dvol = fetch_deribit_dvol(crypto["deribit_dvol_url"],
                              crypto["deribit_currency"], hist)
    ws_crypto = fetch_ws_crypto(yahoo["mstr"], yahoo["ibit"], yahoo["coin"],
                                yahoo["ndx"], hist)
    sc_sol = fetch_stablecoins(crypto["stablecoins_sol_url"])
    sc_hl = fetch_stablecoins(crypto["stablecoins_hl_url"])
    chain = pd.concat({"sol": sc_sol, "hl": sc_hl}, axis=1).sort_index()
    alt_closes = fetch_alt_rotation(yahoo["btc"], yahoo["eth"],
                                    yahoo["sol"], hist)
    btc = alt_closes["btc"]
    alt_rotation = pd.DataFrame({"sol_btc": alt_closes["sol"] / btc,
                                 "eth_btc": alt_closes["eth"] / btc})
    dex = fetch_llama_chart(crypto["dex_volume_url"], 1e9)      # USD -> mld
    fees = fetch_llama_chart(crypto["protocol_fees_url"], 1e6)  # USD -> mln

    # 1) HY OAS
    hy_d5 = hy.diff(int(win["delta_5d"])) * 100.0     # % -> bp
    hy_d20 = hy.diff(int(win["delta_20d"])) * 100.0   # % -> bp
    hy_val, hy_date = last_point(hy)
    hy_z = rolling_zscore(hy_d5, int(win["zscore_hy"]))

    # 2) SOFR - IORB spread, in basis points
    spread = (sofr - iorb).dropna() * 100.0
    sma = spread.rolling(int(win["sma_5"])).mean()
    sp_val, sp_date = last_point(spread)
    sp_z = rolling_zscore(spread, int(win["zscore_sofr"]))

    # 3) Net liquidity and bank reserves, in billions of USD
    book = pd.DataFrame({"walcl": walcl, "wtregon": wtregon,
                         "wresbal": wresbal}).dropna()
    book["rrp"] = rrp.reindex(book.index, method="ffill")
    book = book.dropna()
    net = book["walcl"] - book["wtregon"] - book["rrp"]
    reserves = book["wresbal"]
    net_d1 = net.diff(int(win["delta_1w"]))
    net_d4 = net.diff(int(win["delta_4w"]))
    res_d1 = reserves.diff(int(win["delta_1w"]))
    res_d4 = reserves.diff(int(win["delta_4w"]))
    net_val, net_date = last_point(net)
    res_val, res_date = last_point(reserves)
    net_z = rolling_zscore(net_d4, int(win["zscore_netliq"]))
    res_z = rolling_zscore(res_d4, int(win["zscore_reserves"]))

    # 4) NFCI
    nfci_d1 = nfci.diff(int(win["delta_1w"]))
    nfci_d4 = nfci.diff(int(win["delta_4w"]))
    nfci_val, nfci_date = last_point(nfci)

    # 4b) 10Y Treasury yield
    dgs10_d5 = dgs10.diff(int(win["delta_5d"])) * 100.0     # % -> bp
    dgs10_d20 = dgs10.diff(int(win["delta_20d"])) * 100.0   # % -> bp
    dgs10_val, dgs10_date = last_point(dgs10)
    dgs10_z = rolling_zscore(dgs10_d5, int(win["zscore_dgs10"]))

    # 5) VIX term structure
    ratio = (vix_df["vix"] / vix_df["vix3m"]).dropna()
    ratio_d5 = ratio.diff(int(win["delta_5d"]))
    ratio_val, ratio_date = last_point(ratio)

    # 6) Retail money market funds, already in billions of USD
    mmf_d1 = mmf.diff(int(win["delta_1w"]))
    mmf_d4 = mmf.diff(int(win["delta_4w"]))
    mmf_d13 = mmf.diff(int(win["delta_13w"]))
    mmf_val, mmf_date = last_point(mmf)
    mmf_z = rolling_zscore(mmf_d4, int(win["zscore_mmf"]))

    # 7) Capital rotation: XLY/XLP and IWM/SPY ratios, in percent changes
    xly_xlp = rotation["xly_xlp"]
    iwm_spy = rotation["iwm_spy"]
    xly_xlp_d5 = xly_xlp.pct_change(int(win["delta_5d"])) * 100.0
    xly_xlp_d20 = xly_xlp.pct_change(int(win["delta_20d"])) * 100.0
    iwm_spy_d5 = iwm_spy.pct_change(int(win["delta_5d"])) * 100.0
    iwm_spy_d20 = iwm_spy.pct_change(int(win["delta_20d"])) * 100.0
    rot_val, rot_date = last_point(xly_xlp)
    xly_xlp_z = rolling_zscore(xly_xlp_d5, int(win["zscore_rotation"]))
    iwm_spy_z = rolling_zscore(iwm_spy_d5, int(win["zscore_rotation"]))

    # 8) Stablecoin liquidity, in billions of USD
    sc_sma30 = sc.rolling(int(win["sma_30"])).mean()
    sc_d7 = sc.diff(int(win["delta_7d"]))
    sc_d30 = sc.diff(int(win["delta_30d"]))
    sc_d30_pct = sc.pct_change(int(win["delta_30d"])) * 100.0
    sc_d90_pct = sc.pct_change(int(win["delta_90d"])) * 100.0
    sc_val, sc_date = last_point(sc)
    sc_z = rolling_zscore(sc_d7, int(win["zscore_crypto"]))

    # 9) Crypto Fear & Greed index, on a 0-100 scale
    fng_sma14 = fng.rolling(int(win["sma_14"])).mean()
    fng_sma30 = fng.rolling(int(win["sma_30"])).mean()
    fng_d7 = fng.diff(int(win["delta_7d"]))
    fng_val, fng_date = last_point(fng)
    fng_z = rolling_zscore(fng, int(win["zscore_crypto"]))

    # 10) BTC implied volatility (Deribit DVOL), in volatility points
    dvol_sma30 = dvol.rolling(int(win["sma_30"])).mean()
    dvol_d5 = dvol.diff(int(win["delta_5d"]))
    dvol_d20 = dvol.diff(int(win["delta_20d"]))
    dvol_val, dvol_date = last_point(dvol)
    dvol_z = rolling_zscore(dvol, int(win["zscore_crypto"]))

    # 11) Wall Street crypto proxy: MSTR/IBIT and COIN/NDX, in percent changes
    mstr_ibit = ws_crypto["mstr_ibit"]
    coin_ndx = ws_crypto["coin_ndx"]
    mstr_ibit_d5 = mstr_ibit.pct_change(int(win["delta_5d"])) * 100.0
    mstr_ibit_d20 = mstr_ibit.pct_change(int(win["delta_20d"])) * 100.0
    coin_ndx_d5 = coin_ndx.pct_change(int(win["delta_5d"])) * 100.0
    coin_ndx_d20 = coin_ndx.pct_change(int(win["delta_20d"])) * 100.0
    ws_val, ws_date = last_point(mstr_ibit)
    mstr_ibit_z = rolling_zscore(mstr_ibit_d5, int(win["zscore_crypto"]))
    coin_ndx_z = rolling_zscore(coin_ndx_d5, int(win["zscore_crypto"]))

    # 12) Chain stablecoins: Solana vs Hyperliquid L1, in billions of USD.
    #     Outer join keeps the full Solana history; HL L1 (shorter history)
    #     simply starts later, with leading NaNs turned into null in JSON.
    sol = chain["sol"]
    hl = chain["hl"]
    sol_clean = sol.dropna()
    hl_clean = hl.dropna()
    sol_d7 = sol_clean.pct_change(int(win["delta_7d"])) * 100.0
    sol_d30 = sol_clean.pct_change(int(win["delta_30d"])) * 100.0
    hl_d7 = hl_clean.pct_change(int(win["delta_7d"])) * 100.0
    hl_d30 = hl_clean.pct_change(int(win["delta_30d"])) * 100.0
    ch_val, ch_date = last_point(sol)
    sol_z = rolling_zscore(sol_clean.diff(int(win["delta_7d"])),
                           int(win["zscore_crypto"]))
    hl_z = rolling_zscore(hl_clean.diff(int(win["delta_7d"])),
                          int(win["zscore_crypto"]))

    # 13) Altcoin rotation: SOL/BTC and ETH/BTC, in percent changes
    sol_btc = alt_rotation["sol_btc"]
    eth_btc = alt_rotation["eth_btc"]
    sol_btc_d7 = sol_btc.pct_change(int(win["delta_7d"])) * 100.0
    sol_btc_d30 = sol_btc.pct_change(int(win["delta_30d"])) * 100.0
    eth_btc_d7 = eth_btc.pct_change(int(win["delta_7d"])) * 100.0
    eth_btc_d30 = eth_btc.pct_change(int(win["delta_30d"])) * 100.0
    alt_val, alt_date = last_point(sol_btc)
    sol_btc_z = rolling_zscore(sol_btc_d7, int(win["zscore_crypto"]))
    eth_btc_z = rolling_zscore(eth_btc_d7, int(win["zscore_crypto"]))

    # 14) On-chain activity: global DEX volume (mld USD) and protocol fees
    #     (mln USD), smoothed with a 7-day MA to damp the weekly noise
    dex_sma7 = dex.rolling(int(win["sma_7"])).mean()
    fees_sma7 = fees.rolling(int(win["sma_7"])).mean()
    onchain = pd.DataFrame({"dex_vol": dex_sma7, "fees": fees_sma7}).dropna()
    dex_d7 = onchain["dex_vol"].pct_change(int(win["delta_7d"])) * 100.0
    dex_d30 = onchain["dex_vol"].pct_change(int(win["delta_30d"])) * 100.0
    fees_d7 = onchain["fees"].pct_change(int(win["delta_7d"])) * 100.0
    fees_d30 = onchain["fees"].pct_change(int(win["delta_30d"])) * 100.0
    oc_val, oc_date = last_point(onchain["dex_vol"])
    dex_z = rolling_zscore(onchain["dex_vol"], int(win["zscore_crypto"]))
    fees_z = rolling_zscore(onchain["fees"], int(win["zscore_crypto"]))

    # 15) BTC cycle: Mayer multiple (BTC / 200D SMA) and drawdown from ATH
    btc_sma200 = btc.rolling(int(win["sma_200"])).mean()
    mayer = btc / btc_sma200
    btc_ath = btc.cummax()
    drawdown = (btc / btc_ath - 1.0) * 100.0
    mayer_d30 = mayer.diff(int(win["delta_30d"]))
    btc_cycle = pd.DataFrame({"mayer": mayer, "drawdown": drawdown}).dropna()
    bc_val, bc_date = last_point(btc_cycle["mayer"])

    latest = max(hy.index[-1], net.index[-1], nfci.index[-1], ratio.index[-1],
                 mmf.index[-1], rotation.index[-1], sc.index[-1], fng.index[-1],
                 dvol.index[-1], ws_crypto.index[-1], chain.index[-1],
                 alt_rotation.index[-1], onchain.index[-1], btc_cycle.index[-1])
    cutoff = latest - pd.Timedelta(days=hist)

    series = {
        "hy_oas": frame_json(hy.to_frame("value"), cutoff),
        "sofr_iorb": frame_json(
            pd.DataFrame({"spread": spread, "sma": sma}), cutoff),
        "liquidity": frame_json(
            pd.DataFrame({"net_liquidity": net, "reserves": reserves}), cutoff),
        "nfci": frame_json(nfci.to_frame("value"), cutoff),
        "dgs10": frame_json(dgs10.to_frame("value"), cutoff),
        "vix": frame_json(pd.DataFrame({"ratio": ratio}), cutoff),
        "mmf": frame_json(mmf.to_frame("value"), cutoff),
        "rotation": frame_json(rotation, cutoff),
        "stablecoins": frame_json(
            pd.DataFrame({"value": sc, "sma_30": sc_sma30}), cutoff),
        "fng": frame_json(
            pd.DataFrame({"value": fng, "sma_14": fng_sma14}), cutoff),
        "dvol": frame_json(
            pd.DataFrame({"value": dvol, "sma_30": dvol_sma30}), cutoff),
        "ws_crypto": frame_json(ws_crypto, cutoff),
        "chain_stables": frame_json(chain, cutoff),
        "alt_rotation": frame_json(alt_rotation, cutoff),
        "onchain_activity": frame_json(onchain, cutoff),
        "btc_cycle": frame_json(btc_cycle, cutoff),
    }
    metrics = {
        "hy_oas": {"date": hy_date, "value": hy_val,
                   "delta_5d": last_value(hy_d5), "delta_20d": last_value(hy_d20),
                   "zscore": hy_z},
        "sofr_iorb": {"date": sp_date, "value": sp_val,
                      "sma_5": last_value(sma), "zscore": sp_z},
        "net_liquidity": {"date": net_date, "value": net_val,
                          "delta_1w": last_value(net_d1),
                          "delta_4w": last_value(net_d4), "zscore": net_z},
        "reserves": {"date": res_date, "value": res_val,
                     "delta_1w": last_value(res_d1),
                     "delta_4w": last_value(res_d4), "zscore": res_z},
        "nfci": {"date": nfci_date, "value": nfci_val,
                 "delta_1w": last_value(nfci_d1), "delta_4w": last_value(nfci_d4),
                 "streak": streak(nfci)},
        "dgs10": {"date": dgs10_date, "value": dgs10_val,
                  "delta_5d": last_value(dgs10_d5),
                  "delta_20d": last_value(dgs10_d20), "zscore": dgs10_z},
        "vix": {"date": ratio_date, "ratio": ratio_val,
                "delta_5d": last_value(ratio_d5),
                "vix": last_value(vix_df["vix"]),
                "vix3m": last_value(vix_df["vix3m"])},
        "mmf": {"date": mmf_date, "value": mmf_val,
                "delta_1w": last_value(mmf_d1), "delta_4w": last_value(mmf_d4),
                "delta_13w": last_value(mmf_d13), "zscore": mmf_z},
        "rotation": {"date": rot_date,
                     "xly_xlp": rot_val,
                     "xly_xlp_d5": last_value(xly_xlp_d5),
                     "xly_xlp_d20": last_value(xly_xlp_d20),
                     "xly_xlp_z": xly_xlp_z,
                     "iwm_spy": last_value(iwm_spy),
                     "iwm_spy_d5": last_value(iwm_spy_d5),
                     "iwm_spy_d20": last_value(iwm_spy_d20),
                     "iwm_spy_z": iwm_spy_z},
        "stablecoins": {"date": sc_date, "value": sc_val,
                        "delta_7d": last_value(sc_d7),
                        "delta_30d": last_value(sc_d30),
                        "delta_30d_pct": last_value(sc_d30_pct),
                        "delta_90d_pct": last_value(sc_d90_pct),
                        "zscore": sc_z},
        "fng": {"date": fng_date, "value": fng_val,
                "delta_7d": last_value(fng_d7),
                "sma_14": last_value(fng_sma14),
                "sma_30": last_value(fng_sma30),
                "zscore": fng_z},
        "dvol": {"date": dvol_date, "value": dvol_val,
                 "delta_5d": last_value(dvol_d5),
                 "delta_20d": last_value(dvol_d20),
                 "sma_30": last_value(dvol_sma30), "zscore": dvol_z},
        "ws_crypto": {"date": ws_date,
                      "mstr_ibit": ws_val,
                      "mstr_ibit_d5": last_value(mstr_ibit_d5),
                      "mstr_ibit_d20": last_value(mstr_ibit_d20),
                      "mstr_ibit_z": mstr_ibit_z,
                      "coin_ndx": last_value(coin_ndx),
                      "coin_ndx_d5": last_value(coin_ndx_d5),
                      "coin_ndx_d20": last_value(coin_ndx_d20),
                      "coin_ndx_z": coin_ndx_z},
        "chain_stables": {"date": ch_date, "sol": ch_val,
                          "sol_d7": last_value(sol_d7),
                          "sol_d30": last_value(sol_d30),
                          "sol_z": sol_z,
                          "hl": last_value(hl),
                          "hl_d7": last_value(hl_d7),
                          "hl_d30": last_value(hl_d30),
                          "hl_z": hl_z},
        "alt_rotation": {"date": alt_date,
                         "sol_btc": alt_val,
                         "sol_btc_d7": last_value(sol_btc_d7),
                         "sol_btc_d30": last_value(sol_btc_d30),
                         "sol_btc_z": sol_btc_z,
                         "eth_btc": last_value(eth_btc),
                         "eth_btc_d7": last_value(eth_btc_d7),
                         "eth_btc_d30": last_value(eth_btc_d30),
                         "eth_btc_z": eth_btc_z},
        "onchain_activity": {"date": oc_date, "dex_vol": oc_val,
                             "dex_d7": last_value(dex_d7),
                             "dex_d30": last_value(dex_d30),
                             "dex_z": dex_z,
                             "fees": last_value(onchain["fees"]),
                             "fees_d7": last_value(fees_d7),
                             "fees_d30": last_value(fees_d30),
                             "fees_z": fees_z},
        "btc_cycle": {"date": bc_date, "mayer": bc_val,
                      "mayer_d30": last_value(mayer_d30),
                      "drawdown": last_value(drawdown),
                      "btc": last_value(btc),
                      "sma_200": last_value(btc_sma200),
                      "ath": last_value(btc_ath)},
    }
    meta = {
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "history_days": hist,
        "ranges": cfg["charts"]["range"],
        "colors": cfg["colors"],
    }
    return {"meta": meta, "series": series, "metrics": metrics}


def _num(value, nd: int = 2) -> str:
    return "n/a" if value is None else f"{value:.{nd}f}"


def _sgn(value, nd: int = 2) -> str:
    return "n/a" if value is None else f"{value:+.{nd}f}"


def build_message(state: dict) -> str:
    m = state["metrics"]
    hy, so = m["hy_oas"], m["sofr_iorb"]
    nl, rs = m["net_liquidity"], m["reserves"]
    nf, vx = m["nfci"], m["vix"]
    dg = m["dgs10"]
    mm, rt = m["mmf"], m["rotation"]
    sc, fg = m["stablecoins"], m["fng"]
    dv, ws = m["dvol"], m["ws_crypto"]
    ch, alt = m["chain_stables"], m["alt_rotation"]
    on, bc = m["onchain_activity"], m["btc_cycle"]
    return "\n".join([
        f"<b>macro-pulse</b> — {state['meta']['generated_at'][:10]}",
        "",
        "<b>Gospodarka</b>",
        f"HY OAS: <b>{_num(hy['value'])}</b> "
        f"(d5 {_sgn(hy['delta_5d'])} pb, d20 {_sgn(hy['delta_20d'])} pb, "
        f"Z {_sgn(hy['zscore'])})",
        f"SOFR-IORB: <b>{_sgn(so['value'])} pb</b> "
        f"(SMA5 {_num(so['sma_5'])} pb, Z {_sgn(so['zscore'])})",
        f"Net Liquidity: <b>{_num(nl['value'], 1)} mld USD</b> "
        f"(d1w {_sgn(nl['delta_1w'], 1)}, d4w {_sgn(nl['delta_4w'], 1)}, "
        f"Z {_sgn(nl['zscore'])})",
        f"Bank Reserves: <b>{_num(rs['value'], 1)} mld USD</b> "
        f"(d1w {_sgn(rs['delta_1w'], 1)}, d4w {_sgn(rs['delta_4w'], 1)}, "
        f"Z {_sgn(rs['zscore'])})",
        f"NFCI: <b>{_num(nf['value'], 3)}</b> "
        f"(d1w {_sgn(nf['delta_1w'], 3)}, d4w {_sgn(nf['delta_4w'], 3)}, "
        f"streak {_sgn(nf['streak'], 0)})",
        f"US 10Y: <b>{_num(dg['value'])}%</b> "
        f"(d5 {_sgn(dg['delta_5d'])} pb, d20 {_sgn(dg['delta_20d'])} pb, "
        f"Z {_sgn(dg['zscore'])})",
        f"VIX Ratio: <b>{_num(vx['ratio'], 3)}</b> "
        f"(VIX {_num(vx['vix'])}, VIX3M {_num(vx['vix3m'])}, "
        f"d5 {_sgn(vx['delta_5d'], 3)})",
        f"MMF (WRMFNS): <b>{_num(mm['value'], 1)} mld USD</b> "
        f"(d1w {_sgn(mm['delta_1w'], 1)}, d4w {_sgn(mm['delta_4w'], 1)}, "
        f"d13w {_sgn(mm['delta_13w'], 1)}, Z {_sgn(mm['zscore'])})",
        f"Rotation: XLY/XLP <b>{_num(rt['xly_xlp'], 3)}</b> "
        f"(d5 {_sgn(rt['xly_xlp_d5'])}%, d20 {_sgn(rt['xly_xlp_d20'])}%, "
        f"Z {_sgn(rt['xly_xlp_z'])}) | IWM/SPY <b>{_num(rt['iwm_spy'], 3)}</b> "
        f"(d5 {_sgn(rt['iwm_spy_d5'])}%, d20 {_sgn(rt['iwm_spy_d20'])}%, "
        f"Z {_sgn(rt['iwm_spy_z'])})",
        "",
        "<b>Krypto</b>",
        f"Stablecoins: <b>{_num(sc['value'], 1)} mld USD</b> "
        f"(d7 {_sgn(sc['delta_7d'], 1)}, d30 {_sgn(sc['delta_30d'], 1)} / "
        f"{_sgn(sc['delta_30d_pct'])}%, d90 {_sgn(sc['delta_90d_pct'])}%, "
        f"Z {_sgn(sc['zscore'])})",
        f"Fear & Greed: <b>{_num(fg['value'], 0)}</b> "
        f"(d7 {_sgn(fg['delta_7d'], 0)}, SMA14 {_num(fg['sma_14'], 1)}, "
        f"SMA30 {_num(fg['sma_30'], 1)}, Z {_sgn(fg['zscore'])})",
        f"BTC DVOL: <b>{_num(dv['value'], 1)}%</b> "
        f"(d5 {_sgn(dv['delta_5d'], 1)}, d20 {_sgn(dv['delta_20d'], 1)}, "
        f"SMA30 {_num(dv['sma_30'], 1)}, Z {_sgn(dv['zscore'])})",
        f"WallSt Crypto: MSTR/IBIT <b>{_num(ws['mstr_ibit'], 3)}</b> "
        f"(d5 {_sgn(ws['mstr_ibit_d5'])}%, d20 {_sgn(ws['mstr_ibit_d20'])}%, "
        f"Z {_sgn(ws['mstr_ibit_z'])}) | COIN/NDX <b>{_num(ws['coin_ndx'], 4)}</b> "
        f"(d5 {_sgn(ws['coin_ndx_d5'])}%, d20 {_sgn(ws['coin_ndx_d20'])}%, "
        f"Z {_sgn(ws['coin_ndx_z'])})",
        f"Chain Stables: SOL <b>{_num(ch['sol'], 2)} mld USD</b> "
        f"(d7 {_sgn(ch['sol_d7'])}%, d30 {_sgn(ch['sol_d30'])}%) | "
        f"HL L1 <b>{_num(ch['hl'], 2)} mld USD</b> "
        f"(d7 {_sgn(ch['hl_d7'])}%, d30 {_sgn(ch['hl_d30'])}%)",
        f"Alt Rotation: SOL/BTC <b>{_num(alt['sol_btc'], 5)}</b> "
        f"(d7 {_sgn(alt['sol_btc_d7'])}%, d30 {_sgn(alt['sol_btc_d30'])}%, "
        f"Z {_sgn(alt['sol_btc_z'])}) | ETH/BTC <b>{_num(alt['eth_btc'], 4)}</b> "
        f"(d7 {_sgn(alt['eth_btc_d7'])}%, d30 {_sgn(alt['eth_btc_d30'])}%, "
        f"Z {_sgn(alt['eth_btc_z'])})",
        f"On-Chain (SMA7): DEX <b>{_num(on['dex_vol'], 2)} mld USD</b> "
        f"(d30 {_sgn(on['dex_d30'])}%) | "
        f"Fees <b>{_num(on['fees'], 1)} mln USD</b> "
        f"(d30 {_sgn(on['fees_d30'])}%)",
        f"BTC Cycle: Mayer <b>{_num(bc['mayer'], 2)}</b> "
        f"(d30 {_sgn(bc['mayer_d30'])}) | Drawdown "
        f"<b>{_num(bc['drawdown'], 1)}%</b> "
        f"(BTC {_num(bc['btc'], 0)} / SMA200 {_num(bc['sma_200'], 0)} USD)",
    ])


def send_telegram(token: str, chat_id: str, text: str) -> None:
    resp = requests.post(
        f"https://api.telegram.org/bot{token}/sendMessage",
        data={"chat_id": chat_id, "text": text, "parse_mode": "HTML",
              "disable_web_page_preview": True},
        timeout=20,
    )
    resp.raise_for_status()


def main() -> int:
    parser = argparse.ArgumentParser(description="macro-pulse data fetcher")
    parser.add_argument("--notify", action="store_true",
                        help="send the daily summary to Telegram")
    args = parser.parse_args()

    load_dotenv(ROOT / ".env")
    api_key = os.environ.get("FRED_API_KEY") or None
    cfg = load_config()

    print("[macro-pulse] fetching FRED + Yahoo series ...")
    state = build_state(cfg, api_key)

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    STATE_PATH.write_text(json.dumps(state, ensure_ascii=False, indent=2),
                          encoding="utf-8")
    nl = state["metrics"]["net_liquidity"]
    print(f"[macro-pulse] wrote {STATE_PATH}")
    print(f"[macro-pulse] net liquidity: {nl['value']:.1f} mld USD "
          f"(as of {nl['date']})")

    if args.notify:
        token = os.environ.get("TELEGRAM_BOT_TOKEN")
        chat_id = os.environ.get("TELEGRAM_CHAT_ID")
        if not token or not chat_id:
            print("[macro-pulse] --notify set but TELEGRAM_BOT_TOKEN / "
                  "TELEGRAM_CHAT_ID missing", file=sys.stderr)
            return 1
        send_telegram(token, chat_id, build_message(state))
        print("[macro-pulse] telegram notification sent")
    return 0


if __name__ == "__main__":
    sys.exit(main())
