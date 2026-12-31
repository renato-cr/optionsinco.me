"""The stocks the site screens: a handpicked list. To add one, put its ticker below (dots are fine, e.g. BRK.B)."""

STOCKS = [
    "AAPL", "AMGN", "AMZN", "ANT", "AXP", "BA", "BRK.B", "CAT", "CRM", "CSCO", "CVX", "DIS",
    "GOOGL", "GS", "HD", "HON", "IBM", "JNJ", "JPM", "KO", "MCD", "MMM",
    "MRK", "MSFT", "NKE", "NVDA", "PG", "SHW", "TRV", "UNH", "V", "WMT",
]

UNIVERSES = {"main": STOCKS}


def tickers_for(universe: str) -> list[str]:
    return list(UNIVERSES[universe])


def yahoo_symbol(symbol: str) -> str:
    """Yahoo writes share classes with a dash (BRK-B)."""
    return symbol.replace(".", "-")
