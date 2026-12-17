import json
import re
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup

HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; BTCMonitorBot/1.0)"}
TIMEOUT = 15


def get_json(url, params=None):
    r = requests.get(url, params=params, headers=HEADERS, timeout=TIMEOUT)
    r.raise_for_status()
    return r.json()


def fetch_btc_spot():
    try:
        d = get_json(
            "https://api.coingecko.com/api/v3/simple/price",
            {
                "ids": "bitcoin",
                "vs_currencies": "usd",
                "include_24hr_change": "true",
                "include_24hr_vol": "true",
            },
        )["bitcoin"]
        return {
            "price": round(d["usd"], 2),
            "change_24h": round(d.get("usd_24h_change", 0.0), 2),
            "volume_24h": round(d.get("usd_24h_vol", 0.0), 0),
            "source": "coingecko",
        }
    except Exception:
        d = get_json("https://api.binance.com/api/v3/ticker/24hr", {"symbol": "BTCUSDT"})
        return {
            "price": round(float(d["lastPrice"]), 2),
            "change_24h": round(float(d["priceChangePercent"]), 2),
            "volume_24h": round(float(d["quoteVolume"]), 0),
            "source": "binance",
        }


def fetch_binance_futures():
    fr = get_json("https://fapi.binance.com/fapi/v1/premiumIndex", {"symbol": "BTCUSDT"})
    oi = get_json("https://fapi.binance.com/fapi/v1/openInterest", {"symbol": "BTCUSDT"})
    return {
        "funding_rate_pct": round(float(fr["lastFundingRate"]) * 100, 4),
        "mark_price": round(float(fr["markPrice"]), 2),
        "open_interest_btc": round(float(oi["openInterest"]), 2),
    }


def fetch_mempool():
    fees = get_json("https://mempool.space/api/v1/fees/recommended")
    return {
        "fastest_fee": fees.get("fastestFee"),
        "half_hour_fee": fees.get("halfHourFee"),
        "economy_fee": fees.get("economyFee"),
    }


def fetch_fng():
    d = get_json("https://api.alternative.me/fng/", {"limit": 1})["data"][0]
    return {"value": int(d["value"]), "classification": d["value_classification"]}


def fetch_yahoo(symbol):
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
    d = get_json(url, {"range": "5d", "interval": "1d"})
    meta = d["chart"]["result"][0]["meta"]
    price = meta.get("regularMarketPrice")
    prev = meta.get("chartPreviousClose") or meta.get("previousClose")
    chg_pct = round(((price - prev) / prev) * 100, 2) if price and prev else None
    return {"symbol": symbol, "price": price, "change_pct": chg_pct}


def parse_etf_num(text):
    t = text.strip().replace(",", "")
    if not t or t in ("-", "—"):
        return 0.0
    neg = t.startswith("(") and t.endswith(")")
    t = t.strip("()$")
    try:
        val = float(t)
        return -val if neg else val
    except ValueError:
        return None


def fetch_farside_etf():
    r = requests.get("https://farside.co.uk/btc/", headers=HEADERS, timeout=TIMEOUT)
    r.raise_for_status()
    soup = BeautifulSoup(r.text, "html.parser")
    rows = []
    for tr in soup.select("table tr"):
        cols = [c.get_text(strip=True) for c in tr.find_all(["td", "th"])]
        if len(cols) < 3:
            continue
        if re.match(r"^\d{1,2}\s+[A-Za-z]{3}\s+\d{4}$", cols[0]):
            total = parse_etf_num(cols[-1])
            if total is not None:
                rows.append({"date": cols[0], "total_m": total})
    if not rows:
        raise ValueError("No ETF flow rows parsed")
    return {"recent_days": rows[-10:], "latest": rows[-1]}


def main():
    now_utc = datetime.now(timezone.utc)
    now_mel = now_utc.astimezone(ZoneInfo("Australia/Melbourne"))
    out = {
        "updated_at_utc": now_utc.isoformat(),
        "updated_at_mel": now_mel.strftime("%Y-%m-%d %H:%M %Z"),
        "status": {},
    }
    tasks = {
        "btc": fetch_btc_spot,
        "futures": fetch_binance_futures,
        "mempool": fetch_mempool,
        "fear_greed": fetch_fng,
        "mstr": lambda: fetch_yahoo("MSTR"),
        "dxy": lambda: fetch_yahoo("DX-Y.NYB"),
        "us10y": lambda: fetch_yahoo("^TNX"),
        "etf_flows": fetch_farside_etf,
    }
    for key, fn in tasks.items():
        try:
            out[key] = fn()
            out["status"][key] = "ok"
        except Exception as e:
            out["status"][key] = f"error: {type(e).__name__}"

    with open("data.json", "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    print("Saved data.json:", out["status"])


if __name__ == "__main__":
    main()
