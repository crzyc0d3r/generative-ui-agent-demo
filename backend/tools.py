"""Deterministic stand-in tools so the demo runs offline.

Each returns plain data; the agent decides which registered component
should display it. Swap these for real API calls without touching the UI.
"""

from __future__ import annotations

import hashlib
import re
from typing import Any, Dict, List, Optional, Tuple

CONDITIONS = ["Sunny", "Partly cloudy", "Overcast", "Light rain", "Showers", "Windy", "Clear"]


def _seed(text: str) -> int:
    return int(hashlib.sha1(text.lower().encode("utf-8")).hexdigest()[:8], 16)


def get_weather(city: str) -> Dict[str, Any]:
    s = _seed(city)
    temp = 8 + (s % 20)
    days = ["Mon", "Tue", "Wed", "Thu", "Fri"]
    forecast = [
        {"day": d, "high_c": temp + ((s >> (i + 1)) % 5), "low_c": temp - 4 - ((s >> (i + 3)) % 4), "condition": CONDITIONS[(s >> i) % len(CONDITIONS)]}
        for i, d in enumerate(days)
    ]
    return {"city": city.strip().title(), "temp_c": temp, "condition": CONDITIONS[s % len(CONDITIONS)], "forecast": forecast}


def parse_transfer(message: str) -> Optional[Tuple[float, str]]:
    """Extract (amount, recipient) from 'transfer $250 to Alice' style requests."""
    m = re.search(r"(?:\$|€|£)?\s*(\d+(?:[.,]\d+)?)\s*(?:dollars|usd|eur|gbp)?\s+to\s+([A-Za-z][\w .'-]{0,40})", message, re.IGNORECASE)
    if not m:
        return None
    amount = float(m.group(1).replace(",", ""))
    recipient = m.group(2).strip().rstrip(".?!")
    return amount, recipient


def execute_transfer(amount: float, recipient: str) -> Dict[str, Any]:
    ref = "TX-" + hashlib.sha1(f"{amount}:{recipient}".encode("utf-8")).hexdigest()[:8].upper()
    return {"reference": ref, "amount": amount, "recipient": recipient, "status": "completed"}


def build_sales_report(region: str = "all") -> Dict[str, Any]:
    s = _seed(region)
    months = ["Apr", "May", "Jun", "Jul", "Aug", "Sep"]
    series: List[Dict[str, Any]] = []
    rows: List[List[Any]] = []
    for i, m in enumerate(months):
        revenue = 40 + ((s >> i) % 35) + i * 3
        orders = 120 + ((s >> (i + 2)) % 80)
        series.append({"label": m, "value": revenue})
        rows.append([m, f"${revenue}k", orders, f"${revenue * 1000 / orders:,.0f}"])
    return {"region": region, "columns": ["Month", "Revenue", "Orders", "Avg order"], "rows": rows, "series": series}
