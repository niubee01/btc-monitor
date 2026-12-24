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


def fetch_futures(btc_price: Optional[float] = None) -> Dict[str, Any]:
    """同时尝试 OKX 与 Bybit 公开接口（避开 Binance fapi 451）；均成功时取两者资金费率均值。"""
    errors: List[str] = []
    okx_data: Optional[Dict[str, Any]] = None
    bybit_data: Optional[Dict[str, Any]] = None

    # 1. OKX public API (BTC-USDT-SWAP)
    try:
        fr_resp = get_json("https://www.okx.com/api/v5/public/funding-rate?instId=BTC-USDT-SWAP")
        oi_resp = get_json("https://www.okx.com/api/v5/public/open-interest?instId=BTC-USDT-SWAP")
        fr_row = (fr_resp.get("data") or [{}])[0]
        oi_row = (oi_resp.get("data") or [{}])[0]
        funding_dec = float(fr_row["fundingRate"])
        oi_btc = float(oi_row["oiCcy"])
        raw_oi_usd = oi_row.get("oiUsd")
        oi_usd: Optional[float] = None
        if raw_oi_usd not in (None, ""):
            oi_usd = round(float(raw_oi_usd), 2)
        elif btc_price and btc_price > 0:
            oi_usd = round(oi_btc * btc_price, 2)
        okx_data = {
            "funding_rate": funding_dec,
            "open_interest_btc": round(oi_btc, 2),
            "open_interest_usd": oi_usd,
        }
    except Exception as e:
        errors.append(f"okx: {e}")

    # 2. Bybit v5 linear ticker (BTCUSDT)
    try:
        bb_resp = get_json("https://api.bybit.com/v5/market/tickers?category=linear&symbol=BTCUSDT")
        row = (bb_resp.get("result", {}).get("list") or [{}])[0]
        funding_dec = float(row["fundingRate"])
        oi_btc = float(row["openInterest"])
        raw_oi_usd = row.get("openInterestValue")
        oi_usd = round(float(raw_oi_usd), 2) if raw_oi_usd not in (None, "") else (
            round(oi_btc * btc_price, 2) if (btc_price and btc_price > 0) else None
        )
        bybit_data = {
            "funding_rate": funding_dec,
            "open_interest_btc": round(oi_btc, 2),
            "open_interest_usd": oi_usd,
        }
    except Exception as e:
        errors.append(f"bybit: {e}")

    if not okx_data and not bybit_data:
        raise RuntimeError(" | ".join(errors))

    if okx_data and bybit_data:
        avg_fr = (okx_data["funding_rate"] + bybit_data["funding_rate"]) / 2.0
        return {
            "funding_rate": round(avg_fr, 6),
            "funding_rate_pct": round(avg_fr * 100.0, 4),
            "okx_funding_pct": round(okx_data["funding_rate"] * 100.0, 4),
            "bybit_funding_pct": round(bybit_data["funding_rate"] * 100.0, 4),
            "open_interest_btc": okx_data["open_interest_btc"],
            "open_interest_usd": okx_data["open_interest_usd"],
            "oi_change_24h": None,
            "source": "okx+bybit",
        }

    src = "okx" if okx_data else "bybit"
    chosen = okx_data or bybit_data
    out_single: Dict[str, Any] = {
        "funding_rate": round(chosen["funding_rate"], 6),
        "funding_rate_pct": round(chosen["funding_rate"] * 100.0, 4),
        "open_interest_btc": chosen["open_interest_btc"],
        "open_interest_usd": chosen["open_interest_usd"],
        "oi_change_24h": None,
        "source": src,
    }
    if okx_data:
        out_single["okx_funding_pct"] = round(okx_data["funding_rate"] * 100.0, 4)
    if bybit_data:
        out_single["bybit_funding_pct"] = round(bybit_data["funding_rate"] * 100.0, 4)
    return out_single


def fetch_oi_total(history: List[Dict[str, Any]]) -> Dict[str, Any]:
    """CoinGecko 各交易所 BTC 永续 OI 加总（不含交割合约）。history 含 count 用于 24h 覆盖数一致性校验。"""
    rows = get_json("https://api.coingecko.com/api/v3/derivatives")
    values = [
        float(r["open_interest"]) for r in rows
        if r.get("index_id") == "BTC" and r.get("contract_type") == "perpetual" and r.get("open_interest")
    ]
    total = sum(values)
    cur_count = len(values)
    if cur_count < 10 or not 5e9 < total < 200e9:
        raise ValueError(f"OI 合计异常: {cur_count} 条, {total:.0f} USD")
    now = int(dt.datetime.now(dt.timezone.utc).timestamp())
    history = [h for h in history if now - h["t"] <= 40 * 3600]
    old = [
        h for h in history
        if 20 * 3600 <= now - h["t"] <= 28 * 3600
        and (
            "count" not in h or h["count"] is None
            or (cur_count >= 20 and abs(cur_count - h["count"]) <= 2)
        )
    ]
    change = None
    if old:
        base = min(old, key=lambda h: abs(now - h["t"] - 86400))["usd"]
        calc = round((total - base) / base * 100.0, 2) if base > 0 else None
        if calc is not None and abs(calc) <= 35.0:
            change = calc
    return {
        "usd": round(total, 2),
        "change_24h": change,
        "count": cur_count,
        "history": history + [{"t": now, "usd": round(total, 2), "count": cur_count}],
        "source": "coingecko",
    }



def fetch_coinbase_premium(prev_history: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """Coinbase BTC/USD 相对 OKX (回退 Binance) BTC/USDT 溢价 (%)，按墨尔本日期去重保留最近 7 天。"""
    cb_data = get_json("https://api.coinbase.com/v2/prices/BTC-USD/spot")
    cb_price = float(cb_data["data"]["amount"])

    ref_price: Optional[float] = None
    ref_source = ""
    try:
        okx_data = get_json("https://www.okx.com/api/v5/market/ticker?instId=BTC-USDT")
        ref_price = float(okx_data["data"][0]["last"])
        ref_source = "okx"
    except Exception:
        bn_data = get_json("https://api.binance.com/api/v3/ticker/price?symbol=BTCUSDT")
        ref_price = float(bn_data["price"])
        ref_source = "binance"

    if not ref_price or ref_price <= 0:
        raise ValueError("Invalid reference BTC/USDT price for Coinbase premium")

    premium_pct = round((cb_price - ref_price) / ref_price * 100.0, 4)
    now_mel = dt.datetime.now(dt.timezone.utc).astimezone(ZoneInfo("Australia/Melbourne"))
    today_str = now_mel.strftime("%Y-%m-%d")

    by_date: Dict[str, Dict[str, Any]] = {}
    if isinstance(prev_history, list):
        for item in prev_history:
            if not isinstance(item, dict):
                continue
            d_str = str(item.get("date", "")).strip()
            if not re.match(r"^\d{4}-\d{2}-\d{2}$", d_str):
                continue
            pct_val = item.get("pct")
            if isinstance(pct_val, (int, float)) and not isinstance(pct_val, bool):
                by_date[d_str] = {"date": d_str, "pct": round(float(pct_val), 4)}

    by_date[today_str] = {"date": today_str, "pct": premium_pct}
    history_7d = [by_date[k] for k in sorted(by_date.keys())][-7:]

    return {
        "pct": premium_pct,
        "cb_price": round(cb_price, 2),
        "ref_price": round(ref_price, 2),
        "ref_source": ref_source,
        "history_7d": history_7d,
    }


def fetch_mstr_treasury(prev_holdings: int = 855000) -> Dict[str, Any]:
    """CoinGecko 上市公司持币数据；偏离上次持仓超过 10% 视为异常。"""
    rows = get_json("https://api.coingecko.com/api/v3/companies/public_treasury/bitcoin")["companies"]
    row = next(r for r in rows if str(r.get("symbol", "")).upper().startswith("MSTR"))
    holdings = float(row["total_holdings"])
    cost = float(row["total_entry_value_usd"])
    if not (abs(holdings / prev_holdings - 1) <= 0.10 and cost > 0):
        raise ValueError(f"MSTR 持仓异常: {holdings}, {cost}")
    return {"holdings": int(holdings), "avg_cost": round(cost / holdings), "source": "coingecko"}


def fetch_mempool() -> Dict[str, Any]:
    fees = get_json("https://mempool.space/api/v1/fees/recommended")
    pool = get_json("https://mempool.space/api/mempool")
    return {
        "count": int(pool["count"]),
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
    """Yahoo Finance Chart JSON 接口（免 Key）。对 ^TNX 额外记录 change_bps 避免混淆相对百分比与基点。"""
    encoded = requests.utils.quote(symbol, safe="")
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{encoded}?interval=1d&range=5d"
    data = get_json(url)
    meta = data["chart"]["result"][0]["meta"]
    price = float(meta["regularMarketPrice"])
    # chartPreviousClose 是整个 range 之前的收盘价；这里改取前一交易日收盘价
    res = data["chart"]["result"][0]
    offset = int(meta.get("gmtoffset") or 0)
    market_ts = int(meta["regularMarketTime"]) + offset
    today = market_ts // 86400
    market_date = dt.datetime.fromtimestamp(market_ts, tz=dt.timezone.utc).strftime("%m/%d")
    closes = [
        c for t, c in zip(res.get("timestamp") or [], res["indicators"]["quote"][0].get("close") or [])
        if c is not None and (t + offset) // 86400 < today
    ]
    if not closes:
        raise ValueError(f"{symbol}: 没有前一交易日收盘价")
    prev = float(closes[-1])
    change_pct = ((price - prev) / prev) * 100.0 if prev else 0.0
    result: Dict[str, Any] = {
        "price": round(price, 2),
        "change_pct": round(change_pct, 2),
        "market_date": market_date,
    }
    if symbol == "^TNX":
        # ^TNX 报价单位为百分点（如 5.01 = 5.01%），乘以 100 即近似基点变动 (bp)
        result["change_bps"] = round((price - prev) * 100.0, 1)
    return result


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

    # 1. 从 thead 或首个含 th 的行定位精确的 "Total" 列及 "IBIT" 列索引
    total_col_idx: Optional[int] = None
    ibit_col_idx: Optional[int] = None
    header_rows = table.find_all("tr")
    for tr in header_rows[:3]:
        cells = [c.get_text(" ", strip=True) for c in tr.find_all(["th", "td"])]
        for idx, label in enumerate(cells):
            lbl_low = label.strip().lower()
            if lbl_low == "total" and total_col_idx is None:
                total_col_idx = idx
            elif lbl_low == "ibit" and ibit_col_idx is None:
                ibit_col_idx = idx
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

        missing_count = 0
        dash_count = 0
        for c in tds[1:total_col_idx]:
            cell_text = c.get_text(" ", strip=True).replace("\xa0", "").strip()
            if cell_text == "" or cell_text.upper() in {"TBD", "N/A"}:
                missing_count += 1
            elif cell_text in {"-", "–", "—"}:
                dash_count += 1

        ibit_pending = False
        if ibit_col_idx is not None and ibit_col_idx < len(tds):
            ibit_text = tds[ibit_col_idx].get_text(" ", strip=True).replace("\xa0", "").strip()
            if ibit_text == "" or ibit_text.upper() in {"TBD", "N/A"} or ibit_text in {"-", "–", "—"}:
                ibit_pending = True

        raw_total = tds[total_col_idx].get_text(" ", strip=True)
        total_val = parse_farside_number(raw_total)
        is_pending = (total_val is None) or (missing_count > 0) or ibit_pending
        pending_note = None
        if missing_count > 0:
            pending_note = f"缺 {missing_count} 家"
        elif ibit_pending:
            pending_note = "缺 IBIT"

        parsed_rows.append({
            "date": date_str,
            "total_m": round(total_val, 1) if total_val is not None else None,
            "pending": is_pending,
            "missing_count": missing_count,
            "dash_count": dash_count,
            "ibit_pending": ibit_pending,
            "pending_note": pending_note,
        })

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
    result = parse_farside_etf_html(resp.text, limit=limit)
    # 36 小时规则：36h 内若 Total 为空/有空白/IBIT 为 '-' 则保留 pending 与 pending_note；
    # 超过 36h 且已有 Total 数字时强制收口为 pending=False，避免历史行卡住
    now_ny = dt.datetime.now(ZoneInfo("America/New_York")).replace(tzinfo=None)
    recent_days = result.get("recent_days", [])
    for row in recent_days:
        if row.get("date"):
            day = dt.datetime.strptime(row["date"], "%d %b %Y")
            if now_ny >= day + dt.timedelta(hours=36) and row.get("total_m") is not None:
                row["pending"] = False
                row["pending_note"] = None
            elif now_ny < day + dt.timedelta(hours=36):
                if row.get("total_m") is None or row.get("missing_count", 0) > 0 or row.get("ibit_pending"):
                    row["pending"] = True
                    if row.get("missing_count", 0) > 0:
                        row["pending_note"] = f"缺 {row['missing_count']} 家"
                    elif row.get("ibit_pending"):
                        row["pending_note"] = "缺 IBIT"
    if recent_days:
        latest = dict(recent_days[-1])
        latest["pending"] = recent_days[-1]["pending"]
        latest["missing_count"] = recent_days[-1]["missing_count"]
        latest["dash_count"] = recent_days[-1].get("dash_count", 0)
        latest["ibit_pending"] = recent_days[-1].get("ibit_pending", False)
        latest["pending_note"] = recent_days[-1].get("pending_note")
        result["latest"] = latest
    return result



# ---------------------------------------------------------------------------
# 官方 2027 宏观高波动事件基准日程 (UTC, 已按美国 2027 夏令时 03-14 ~ 11-07 精确换算)
# 来源: Federal Reserve (2026-11-12 修订版, 10月为策略会议无决议, 12月无会议),
#       BLS (CPI / Employment Situation), Bank of Japan (MPM Schedule)
# ---------------------------------------------------------------------------
OFFICIAL_2027_MACRO_EVENTS: List[Dict[str, str]] = [
    # US NFP (非农就业, 08:30 ET)
    {"id": "nfp-2027-01-08", "name": "美国 12月非农就业 (NFP)", "short_name": "美国非农 NFP", "category": "NFP", "country": "US", "datetime_utc": "2027-01-08T13:30:00Z"},
    {"id": "nfp-2027-02-05", "name": "美国 1月非农就业 (NFP)", "short_name": "美国非农 NFP", "category": "NFP", "country": "US", "datetime_utc": "2027-02-05T13:30:00Z"},
    {"id": "nfp-2027-03-05", "name": "美国 2月非农就业 (NFP)", "short_name": "美国非农 NFP", "category": "NFP", "country": "US", "datetime_utc": "2027-03-05T13:30:00Z"},
    {"id": "nfp-2027-04-02", "name": "美国 3月非农就业 (NFP)", "short_name": "美国非农 NFP", "category": "NFP", "country": "US", "datetime_utc": "2027-04-02T12:30:00Z"},
    {"id": "nfp-2027-05-07", "name": "美国 4月非农就业 (NFP)", "short_name": "美国非农 NFP", "category": "NFP", "country": "US", "datetime_utc": "2027-05-07T12:30:00Z"},
    {"id": "nfp-2027-06-04", "name": "美国 5月非农就业 (NFP)", "short_name": "美国非农 NFP", "category": "NFP", "country": "US", "datetime_utc": "2027-06-04T12:30:00Z"},
    {"id": "nfp-2027-07-02", "name": "美国 6月非农就业 (NFP)", "short_name": "美国非农 NFP", "category": "NFP", "country": "US", "datetime_utc": "2027-07-02T12:30:00Z"},
    {"id": "nfp-2027-08-06", "name": "美国 7月非农就业 (NFP)", "short_name": "美国非农 NFP", "category": "NFP", "country": "US", "datetime_utc": "2027-08-06T12:30:00Z"},
    {"id": "nfp-2027-09-03", "name": "美国 8月非农就业 (NFP)", "short_name": "美国非农 NFP", "category": "NFP", "country": "US", "datetime_utc": "2027-09-03T12:30:00Z"},
    {"id": "nfp-2027-10-08", "name": "美国 9月非农就业 (NFP)", "short_name": "美国非农 NFP", "category": "NFP", "country": "US", "datetime_utc": "2027-10-08T12:30:00Z"},
    {"id": "nfp-2027-11-05", "name": "美国 10月非农就业 (NFP)", "short_name": "美国非农 NFP", "category": "NFP", "country": "US", "datetime_utc": "2027-11-05T12:30:00Z"},
    {"id": "nfp-2027-12-03", "name": "美国 11月非农就业 (NFP)", "short_name": "美国非农 NFP", "category": "NFP", "country": "US", "datetime_utc": "2027-12-03T13:30:00Z"},
    # US CPI (消费者物价指数, 08:30 ET)
    {"id": "cpi-2027-01-13", "name": "美国 12月 CPI 通胀数据", "short_name": "美国 CPI", "category": "CPI", "country": "US", "datetime_utc": "2027-01-13T13:30:00Z"},
    {"id": "cpi-2027-02-11", "name": "美国 1月 CPI 通胀数据", "short_name": "美国 CPI", "category": "CPI", "country": "US", "datetime_utc": "2027-02-11T13:30:00Z"},
    {"id": "cpi-2027-03-10", "name": "美国 2月 CPI 通胀数据", "short_name": "美国 CPI", "category": "CPI", "country": "US", "datetime_utc": "2027-03-10T13:30:00Z"},
    {"id": "cpi-2027-04-13", "name": "美国 3月 CPI 通胀数据", "short_name": "美国 CPI", "category": "CPI", "country": "US", "datetime_utc": "2027-04-13T12:30:00Z"},
    {"id": "cpi-2027-05-12", "name": "美国 4月 CPI 通胀数据", "short_name": "美国 CPI", "category": "CPI", "country": "US", "datetime_utc": "2027-05-12T12:30:00Z"},
    {"id": "cpi-2027-06-10", "name": "美国 5月 CPI 通胀数据", "short_name": "美国 CPI", "category": "CPI", "country": "US", "datetime_utc": "2027-06-10T12:30:00Z"},
    {"id": "cpi-2027-07-14", "name": "美国 6月 CPI 通胀数据", "short_name": "美国 CPI", "category": "CPI", "country": "US", "datetime_utc": "2027-07-14T12:30:00Z"},
    {"id": "cpi-2027-08-11", "name": "美国 7月 CPI 通胀数据", "short_name": "美国 CPI", "category": "CPI", "country": "US", "datetime_utc": "2027-08-11T12:30:00Z"},
    {"id": "cpi-2027-09-14", "name": "美国 8月 CPI 通胀数据", "short_name": "美国 CPI", "category": "CPI", "country": "US", "datetime_utc": "2027-09-14T12:30:00Z"},
    {"id": "cpi-2027-10-14", "name": "美国 9月 CPI 通胀数据", "short_name": "美国 CPI", "category": "CPI", "country": "US", "datetime_utc": "2027-10-14T12:30:00Z"},
    {"id": "cpi-2027-11-10", "name": "美国 10月 CPI 通胀数据", "short_name": "美国 CPI", "category": "CPI", "country": "US", "datetime_utc": "2027-11-10T13:30:00Z"},
    {"id": "cpi-2027-12-10", "name": "美国 11月 CPI 通胀数据", "short_name": "美国 CPI", "category": "CPI", "country": "US", "datetime_utc": "2027-12-10T13:30:00Z"},
    # FOMC 利率决议 (14:00 ET, 含 SEP 标注)
    {"id": "fomc-2027-01-27", "name": "美联储 FOMC 利率决议", "short_name": "FOMC 议息", "category": "FOMC", "country": "US", "datetime_utc": "2027-01-27T19:00:00Z"},
    {"id": "fomc-2027-03-17", "name": "美联储 FOMC 决议 + 点阵图", "short_name": "FOMC + SEP", "category": "FOMC", "country": "US", "datetime_utc": "2027-03-17T18:00:00Z"},
    {"id": "fomc-2027-04-28", "name": "美联储 FOMC 利率决议", "short_name": "FOMC 议息", "category": "FOMC", "country": "US", "datetime_utc": "2027-04-28T18:00:00Z"},
    {"id": "fomc-2027-06-09", "name": "美联储 FOMC 决议 + 点阵图", "short_name": "FOMC + SEP", "category": "FOMC", "country": "US", "datetime_utc": "2027-06-09T18:00:00Z"},
    {"id": "fomc-2027-07-28", "name": "美联储 FOMC 利率决议", "short_name": "FOMC 议息", "category": "FOMC", "country": "US", "datetime_utc": "2027-07-28T18:00:00Z"},
    {"id": "fomc-2027-09-15", "name": "美联储 FOMC 决议 + 点阵图", "short_name": "FOMC + SEP", "category": "FOMC", "country": "US", "datetime_utc": "2027-09-15T18:00:00Z"},
    {"id": "fomc-2027-11-17", "name": "美联储 FOMC 决议 + 点阵图", "short_name": "FOMC + SEP", "category": "FOMC", "country": "US", "datetime_utc": "2027-11-17T19:00:00Z"},
    # Bank of Japan 货币政策会议决议 (~03:00 UTC)
    {"id": "boj-2027-01-22", "name": "日本央行 BoJ 利率决议", "short_name": "BoJ 决议", "category": "BoJ", "country": "JP", "datetime_utc": "2027-01-22T03:00:00Z"},
    {"id": "boj-2027-03-18", "name": "日本央行 BoJ 利率决议", "short_name": "BoJ 决议", "category": "BoJ", "country": "JP", "datetime_utc": "2027-03-18T03:00:00Z"},
    {"id": "boj-2027-04-28", "name": "日本央行 BoJ 利率决议", "short_name": "BoJ 决议", "category": "BoJ", "country": "JP", "datetime_utc": "2027-04-28T03:00:00Z"},
    {"id": "boj-2027-06-11", "name": "日本央行 BoJ 利率决议", "short_name": "BoJ 决议", "category": "BoJ", "country": "JP", "datetime_utc": "2027-06-11T03:00:00Z"},
    {"id": "boj-2027-07-22", "name": "日本央行 BoJ 利率决议", "short_name": "BoJ 决议", "category": "BoJ", "country": "JP", "datetime_utc": "2027-07-22T03:00:00Z"},
    {"id": "boj-2027-09-22", "name": "日本央行 BoJ 利率决议", "short_name": "BoJ 决议", "category": "BoJ", "country": "JP", "datetime_utc": "2027-09-22T03:00:00Z"},
    {"id": "boj-2027-10-29", "name": "日本央行 BoJ 利率决议", "short_name": "BoJ 决议", "category": "BoJ", "country": "JP", "datetime_utc": "2027-10-29T03:00:00Z"},
    {"id": "boj-2027-12-17", "name": "日本央行 BoJ 利率决议", "short_name": "BoJ 决议", "category": "BoJ", "country": "JP", "datetime_utc": "2027-12-17T03:00:00Z"},
]


def _format_ff_short_name(title: str, category: str, country: str) -> str:
    """将 ForexFactory 事件标题映射为简洁中文标签；未命中时按单词边界截断，绝不截断半个单词。"""
    tl = title.lower()
    prefix = "美国" if country == "US" else ("日本" if country == "JP" else "")
    rules = [
        ("core pce", "美国核心 PCE"),
        ("pce price index", "美国 PCE"),
        ("final gdp", f"{prefix} GDP 终值"),
        ("advance gdp", f"{prefix} GDP 初值"),
        ("prelim gdp", f"{prefix} GDP 修正"),
        ("gdp", f"{prefix} GDP"),
        ("ueda", "植田和男讲话"),
        ("powell", "鲍威尔讲话"),
        ("core cpi", f"{prefix}核心 CPI"),
        ("cpi", f"{prefix} CPI"),
        ("non-farm", "美国非农 NFP"),
        ("nonfarm", "美国非农 NFP"),
        ("fomc", "FOMC 决议"),
        ("federal funds rate", "FOMC 决议"),
        ("monetary policy statement", "BoJ 决议"),
        ("boj policy rate", "BoJ 决议"),
        ("bank of japan", "BoJ 决议"),
        ("core ppi", f"{prefix}核心 PPI"),
        ("ppi", f"{prefix} PPI"),
        ("retail sales", f"{prefix}零售销售"),
        ("unemployment claims", "美国初请失业金"),
        ("jobless claims", "美国初请失业金"),
        ("ism manufacturing", "ISM 制造业"),
        ("ism services", "ISM 服务业"),
    ]
    for kw, label in rules:
        if kw in tl:
            return label.strip()
    # 未命中则按完整单词边界裁剪（最多 20 字符）
    clean = re.sub(r"\s+", " ", title).strip()
    if len(clean) <= 20:
        return clean
    cut = clean[:20]
    if " " in cut:
        cut = cut.rsplit(" ", 1)[0]
    return cut.strip(" -,:;")


def _parse_iso_utc(s: str) -> dt.datetime:
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(dt.timezone.utc)


def _fetch_forexfactory_high_events() -> List[Dict[str, Any]]:
    """尝试从 ForexFactory 公开 JSON 补充近期 USD/JPY 高重要性事件；失败时静默降级。"""
    urls = [
        "https://nfs.faireconomy.media/ff_calendar_thisweek.json",
        "https://nfs.faireconomy.media/ff_calendar_nextweek.json",
    ]
    out: List[Dict[str, Any]] = []
    for url in urls:
        try:
            resp = requests.get(url, headers=HEADERS, timeout=6)
            if resp.status_code != 200:
                continue
            items = resp.json()
            if not isinstance(items, list):
                continue
            for it in items:
                if str(it.get("impact", "")).lower() != "high":
                    continue
                cur = str(it.get("country", "")).upper()
                if cur not in {"USD", "JPY"}:
                    continue
                title = str(it.get("title", "")).strip()
                raw_date = str(it.get("date", "")).strip()
                if not title or not raw_date:
                    continue
                try:
                    ev_dt = _parse_iso_utc(raw_date)
                except Exception:
                    continue
                tl = title.lower()
                if "fomc" in tl or "federal funds" in tl:
                    cat = "FOMC"
                elif "cpi" in tl:
                    cat = "CPI"
                elif "non-farm" in tl or "nonfarm" in tl or "employment" in tl:
                    cat = "NFP"
                elif "boj" in tl or "bank of japan" in tl or "monetary policy statement" in tl:
                    cat = "BoJ"
                elif "ppi" in tl:
                    cat = "PPI"
                elif "pce" in tl:
                    cat = "PCE"
                else:
                    cat = "MACRO"
                country = "US" if cur == "USD" else "JP"
                ev_id = f"ff-{country.lower()}-{cat.lower()}-{ev_dt.strftime('%Y%m%d%H%M')}"
                out.append(
                    {
                        "id": ev_id,
                        "name": title,
                        "short_name": _format_ff_short_name(title, cat, country),
                        "category": cat,
                        "country": country,
                        "datetime_utc": ev_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
                        "impact": "high",
                        "source": "forexfactory",
                    }
                )
        except Exception:
            continue
    return out


def fetch_macro_events(limit: int = 6, now_utc: Optional[dt.datetime] = None) -> List[Dict[str, Any]]:
    """合并官方 2027 日程与 ForexFactory 近期高影响事件，过滤已结束 >2 小时事件并按时间排序。"""
    now = now_utc or dt.datetime.now(dt.timezone.utc)
    cutoff = now - dt.timedelta(hours=2)

    combined: List[Dict[str, Any]] = [
        {**ev, "impact": "high", "source": "official_2027"}
        for ev in OFFICIAL_2027_MACRO_EVENTS
    ]
    ff_events = _fetch_forexfactory_high_events()

    # 去重：若同日同国家同类别已在官方 2027 日程中，优先保留官方中文命名
    seen_keys = set()
    for ev in combined:
        day = ev["datetime_utc"][:10]
        seen_keys.add((ev["country"], ev["category"], day))

    for ev in ff_events:
        day = ev["datetime_utc"][:10]
        key = (ev["country"], ev["category"], day)
        if key not in seen_keys:
            combined.append(ev)
            seen_keys.add(key)

    upcoming = []
    for ev in combined:
        try:
            ev_dt = _parse_iso_utc(ev["datetime_utc"])
        except Exception:
            continue
        if ev_dt >= cutoff:
            upcoming.append((ev_dt, ev))

    upcoming.sort(key=lambda pair: pair[0])
    return [ev for _, ev in upcoming[:limit]]



def update_daily_history(
    prev_history: List[Dict[str, Any]],
    now_mel: dt.datetime,
    btc_price: Any = None,
    oi_usd_b: Any = None,
    funding_pct: Any = None,
    max_days: int = 14,
) -> List[Dict[str, Any]]:
    """按墨尔本日期去重滚动维护最多 14 天的真实历史快照（不伪造任何鲸鱼数据）。"""
    import math

    def _clean(val: Any, ndigits: int) -> Optional[float]:
        if val is None or isinstance(val, bool):
            return None
        try:
            fval = float(val)
        except (TypeError, ValueError):
            return None
        if not math.isfinite(fval):
            return None
        return round(fval, ndigits)

    by_date: Dict[str, Dict[str, Any]] = {}
    if isinstance(prev_history, list):
        for item in prev_history:
            if not isinstance(item, dict):
                continue
            d_str = str(item.get("date", "")).strip()
            if not re.match(r"^\d{4}-\d{2}-\d{2}$", d_str):
                continue
            lbl = str(item.get("label") or d_str[5:]).strip()
            by_date[d_str] = {
                "date": d_str,
                "label": lbl,
                "btc_price": _clean(item.get("btc_price"), 2),
                "oi_usd_b": _clean(item.get("oi_usd_b"), 2),
                "funding_pct": _clean(item.get("funding_pct"), 4),
            }

    today_str = now_mel.strftime("%Y-%m-%d")
    today_label = now_mel.strftime("%m-%d")
    existing = by_date.get(today_str, {
        "date": today_str,
        "label": today_label,
        "btc_price": None,
        "oi_usd_b": None,
        "funding_pct": None,
    })

    new_btc = _clean(btc_price, 2)
    new_oi = _clean(oi_usd_b, 2)
    new_fr = _clean(funding_pct, 4)

    existing["label"] = today_label
    if new_btc is not None:
        existing["btc_price"] = new_btc
    if new_oi is not None:
        existing["oi_usd_b"] = new_oi
    if new_fr is not None:
        existing["funding_pct"] = new_fr

    by_date[today_str] = existing
    ordered = [by_date[k] for k in sorted(by_date.keys())]
    return ordered[-max_days:]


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
        "oil": dict(prev.get("oil", {})),
        "coinbase_premium": dict(prev.get("coinbase_premium", {})),
        "etf_flows": dict(prev.get("etf_flows", {})),
        "macro_events": list(prev.get("macro_events", [])),
        "oi_total": dict(prev.get("oi_total", {})),
        "mstr_treasury": dict(prev.get("mstr_treasury", {})),
        "daily_history": list(prev.get("daily_history", [])),
    }

    jobs = [
        ("btc", fetch_btc_spot),
        ("futures", lambda: fetch_futures(out.get("btc", {}).get("price"))),
        ("mempool", fetch_mempool),
        ("oi_total", lambda: fetch_oi_total(out.get("oi_total", {}).get("history", []))),
        ("fear_greed", fetch_fng),
        ("mstr", lambda: fetch_yahoo_quote("MSTR")),
        ("mstr_treasury", lambda: fetch_mstr_treasury(out.get("mstr_treasury", {}).get("holdings") or 855000)),
        ("dxy", lambda: fetch_yahoo_quote("DX-Y.NYB")),
        ("us10y", lambda: fetch_yahoo_quote("^TNX")),
        ("oil", lambda: fetch_yahoo_quote("BZ=F")),
        ("coinbase_premium", lambda: fetch_coinbase_premium(out.get("coinbase_premium", {}).get("history_7d", []))),
        ("etf_flows", lambda: fetch_farside_etf(limit=7)),
        ("macro_events", lambda: fetch_macro_events(limit=6, now_utc=now_utc)),
    ]

    for key, fn in jobs:
        try:
            out[key] = fn()
            out["status"][key] = "ok"
        except Exception as e:
            out["status"][key] = f"error: {e}"

    raw_oi_usd = out.get("oi_total", {}).get("usd")
    oi_usd_b_val = (float(raw_oi_usd) / 1e9) if isinstance(raw_oi_usd, (int, float)) else None
    out["daily_history"] = update_daily_history(
        out.get("daily_history", []),
        now_mel,
        btc_price=out.get("btc", {}).get("price"),
        oi_usd_b=oi_usd_b_val,
        funding_pct=out.get("futures", {}).get("funding_rate_pct"),
        max_days=14,
    )

    with open("data.json", "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)

    ok_count = sum(1 for v in out["status"].values() if v == "ok")
    print(f"[fetch_btc_data] {out['updated_at_mel']} — {ok_count}/{len(jobs)} sources OK")


if __name__ == "__main__":
    main()