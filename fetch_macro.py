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
        out[col] = [None if pd.isna(v) else round(float(v), 4)
                    for v in frame[col].to_numpy()]
    return out


