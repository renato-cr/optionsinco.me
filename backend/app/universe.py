"""Ticker universes. Dow 30 is hard-coded (changes rarely); S&P 500 will be added later."""

# Dow Jones Industrial Average — reflects GOOGL replacing VZ (effective 2026-06-29).
DOW_30 = [
    "AAPL", "AMGN", "AMZN", "AXP", "BA", "CAT", "CRM", "CSCO", "CVX", "DIS",
    "GOOGL", "GS", "HD", "HON", "IBM", "JNJ", "JPM", "KO", "MCD", "MMM",
    "MRK", "MSFT", "NKE", "NVDA", "PG", "SHW", "TRV", "UNH", "V", "WMT",
]

UNIVERSES = {"dow": DOW_30}


def tickers_for(universe: str) -> list[str]:
    return list(UNIVERSES[universe])
