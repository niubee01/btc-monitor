#!/usr/bin/env python3
"""
BTC 市场异动与周期监控看板 — 自动数据抓取脚本 (v2)
依赖: pip install requests beautifulsoup4
运行: python3 scripts/fetch_btc_data.py
输出: 仓库根目录 data.json
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

import requests

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json,text/html;q=0.9,*/*;q=0.8",
}
TIMEOUT = 15

DATE_PAT = re.compile(r"^\d{1,2}\s+[A-Za-z]{3}\s+\d{4}$")
SKIP_ROW_PAT = re.compile(r"\b(total|average|minimum|maximum|max|min|seed|fee)\b", re.I)


def load_existing_data(path: str = "data.json") -> Dict[str, Any]:
    """保留上一次成功抓取的数据作为局部接口失败时的优雅回退。"""
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {}


def get_json(url: str) -> Any:
    resp = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
    resp.raise_for_status()
    return resp.json()


def fetch_btc_spot() -> Dict[str, Any]:
    """CoinGecko 优先，Binance 现货兜底。"""
    try:
        data = get_json(
            "https://api.coingecko.com/api/v3/simple/price"
            "?ids=bitcoin&vs_currencies=usd"
            "&include_24hr_change=true&include_24hr_vol=true"
        )
        btc = data.get("bitcoin", {})
        if btc.get("usd"):
            return {
                "price": round(float(btc["usd"]), 2),
                "change_24h": round(float(btc.get("usd_24h_change", 0.0)), 2),
                "volume_24h": round(float(btc.get("usd_24h_vol", 0.0)), 2),
                "source": "coingecko",
            }
    except Exception:
        pass

    bn = get_json("https://api.binance.com/api/v3/ticker/24hr?symbol=BTCUSDT")
    return {
        "price": round(float(bn["lastPrice"]), 2),
        "change_24h": round(float(bn["priceChangePercent"]), 2),
        "volume_24h": round(float(bn["quoteVolume"]), 2),
        "source": "binance",
    }


def fetch_futures() -> Dict[str, Any]:
    prem = get_json("https://fapi.binance.com/fapi/v1/premiumIndex?symbol=BTCUSDT")
    oi = get_json("https://fapi.binance.com/fapi/v1/openInterest?symbol=BTCUSDT")
    return {
        "funding_rate_pct": round(float(prem["lastFundingRate"]) * 100.0, 4),
        "open_interest_btc": round(float(oi["openInterest"]), 2),
    }


def fetch_mempool() -> Dict[str, Any]:
    fees = get_json("https://mempool.space/api/v1/fees/recommended")
    return {
        "fastest_fee": int(fees["fastestFee"]),
        "half_hour_fee": int(fees["halfHourFee"]),
        "economy_fee": int(fees["hourFee"]),
    }


def fetch_fng() -> Dict[str, Any]:
    data = get_json("https://api.alternative.me/fng/?limit=1")
    row = data["data"][0]
    return {
        "value": int(row["value"]),
        "classification": str(row.get("value_classification", "")),
    }


def fetch_yahoo_quote(symbol: str) -> Dict[str, Any]:
    """Yahoo Finance Chart JSON 接口（免 Key）。注意 change_pct 为近 5 个交易日相对涨跌幅。"""
    encoded = requests.utils.quote(symbol, safe="")
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{encoded}?interval=1d&range=5d"
    data = get_json(url)
    meta = data["chart"]["result"][0]["meta"]
    price = float(meta["regularMarketPrice"])
    prev = float(meta.get("chartPreviousClose") or meta.get("previousClose") or price)
    change_pct = ((price - prev) / prev) * 100.0 if prev else 0.0
    return {
        "price": round(price, 2),
        "change_pct": round(change_pct, 2),
    }


def parse_farside_number(text: str) -> Optional[float]:
    """严格解析 Farside 单元格: 空白/'-'/'—' 返回 None (待结算)，括号数字转为负数。"""
    t = text.strip().replace(",", "").replace("$", "").replace("\xa0", "")
    if not t or t in {"-", "—", "–", "N/A", "n/a", "TBD"}:
        return None
    is_neg = False
    if t.startswith("(") and t.endswith(")"):
        is_neg = True
        t = t[1:-1].strip()
    m = re.match(r"^-?\d+(?:\.\d+)?$", t)
    if not m:
        return None
    val = float(m.group(0))
    return -abs(val) if is_neg else val


def parse_farside_etf_html(html_text: str, limit: int = 7) -> Dict[str, Any]:
    """从 Farside Investors HTML 精准定位 Total 列并过滤汇总行，未结算日期保留 pending=True。"""
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html_text, "html.parser")
    table = soup.find("table", class_="etf") or soup.find("table")
    if not table:
        raise ValueError("ETF table not found on farside.co.uk")

    # 1. 从 thead 或首个含 th 的行定位精确的 "Total" 列索引
    total_col_idx: Optional[int] = None
    header_rows = table.find_all("tr")
    for tr in header_rows[:3]:
        cells = [c.get_text(" ", strip=True) for c in tr.find_all(["th", "td"])]
        for idx, label in enumerate(cells):
            if label.strip().lower() == "total":
                total_col_idx = idx
                break
        if total_col_idx is not None:
            break

    if total_col_idx is None:
        raise ValueError("Could not locate exact 'Total' column header in Farside ETF table")

    parsed_rows: List[Dict[str, Any]] = []
    seen_dates = set()

    for tr in table.find_all("tr"):
        tds = tr.find_all("td")
        if len(tds) <= total_col_idx:
            continue
        date_str = tds[0].get_text(" ", strip=True)
        # 严格校验日期格式，跳过 Total / Average / Maximum / Minimum / Seed 等汇总行
        if not DATE_PAT.match(date_str):
            continue
        if SKIP_ROW_PAT.search(date_str):
            continue
        if date_str in seen_dates:
            continue
        seen_dates.add(date_str)

        raw_total = tds[total_col_idx].get_text(" ", strip=True)
        total_val = parse_farside_number(raw_total)
        # 只有空白或 '-' 才视作 pending；解析出数字 (含 0.0) 则标记已结算
        if total_val is None:
            parsed_rows.append({"date": date_str, "total_m": None, "pending": True})
        else:
            parsed_rows.append({"date": date_str, "total_m": round(total_val, 1), "pending": False})

    if not parsed_rows:
        raise ValueError("No valid daily ETF rows parsed from Farside table")

    recent = parsed_rows[-limit:]
    # latest 优先取最近一条，前端根据 pending 字段展示 "待结算 (Pending)" 而非 +$0.0M
    return {
        "recent_days": recent,
        "latest": recent[-1],
    }


def fetch_farside_etf(limit: int = 7) -> Dict[str, Any]:
    resp = requests.get("https://farside.co.uk/btc/", headers=HEADERS, timeout=TIMEOUT)
    resp.raise_for_status()
    return parse_farside_etf_html(resp.text, limit=limit)


def main() -> None:
    prev = load_existing_data("data.json")
    now_utc = dt.datetime.now(dt.timezone.utc)
    now_mel = now_utc.astimezone(ZoneInfo("Australia/Melbourne"))

    out: Dict[str, Any] = {
        "updated_at_mel": now_mel.strftime("%Y-%m-%d %H:%M:%S %Z"),
        "status": {},
        "btc": dict(prev.get("btc", {})),
        "futures": dict(prev.get("futures", {})),
        "mempool": dict(prev.get("mempool", {})),
        "fear_greed": dict(prev.get("fear_greed", {})),
        "mstr": dict(prev.get("mstr", {})),
        "dxy": dict(prev.get("dxy", {})),
        "us10y": dict(prev.get("us10y", {})),
        "etf_flows": dict(prev.get("etf_flows", {})),
    }

    jobs = [
        ("btc", fetch_btc_spot),
        ("futures", fetch_futures),
        ("mempool", fetch_mempool),
        ("fear_greed", fetch_fng),
        ("mstr", lambda: fetch_yahoo_quote("MSTR")),
        ("dxy", lambda: fetch_yahoo_quote("DX-Y.NYB")),
        ("us10y", lambda: fetch_yahoo_quote("^TNX")),
        ("etf_flows", lambda: fetch_farside_etf(limit=7)),
    ]

    for key, fn in jobs:
        try:
            out[key] = fn()
            out["status"][key] = "ok"
        except Exception as e:
            out["status"][key] = f"error: {e}"

    with open("data.json", "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)

    ok_count = sum(1 for v in out["status"].values() if v == "ok")
    print(f"[fetch_btc_data] {out['updated_at_mel']} — {ok_count}/{len(jobs)} sources OK")


if __name__ == "__main__":
    main()
