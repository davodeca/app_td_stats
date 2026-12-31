"""Which market a symbol belongs to: Forex, Gold, Indices, Crypto and the rest.

The weekly vote (app/voting.py) picks one market, and only trades in it count for the score, so a
symbol is placed only when its name leaves no doubt. TradingView, brokers and prop firms name the
same thing differently (XAUUSD, OANDA:XAUUSD, GOLD, MGCG2027, GC1!), and all of those are known
here. Anything else is `sure=False` with a guess: the player is asked, and nothing is counted
until someone has answered.

No database and no web here. MARKETS is the list to extend: add a line and, below, what is in it.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Mapping, Optional

from . import instruments


@dataclass(frozen=True)
class Market:
    id: str
    name: str
    about: str  # what is in it, in a few words


MARKETS: dict[str, Market] = {m.id: m for m in (
    Market("forex", "Forex", "Currency pairs, such as EURUSD"),
    Market("gold", "Gold", "XAUUSD and gold futures"),
    Market("indices", "Indices", "Nasdaq, S&P 500, Dow, DAX"),
    Market("crypto", "Crypto", "Bitcoin, Ether and other coins"),
    Market("stocks", "Stocks", "Single companies, such as TSLA"),
    Market("oil", "Oil and gas", "Crude oil and natural gas"),
    Market("metals", "Other metals", "Silver, copper, platinum"),
    Market("bonds", "Bonds", "Treasury futures"),
    Market("farm", "Farm goods", "Corn, soybeans, wheat"),
)}
BALLOT = ("forex", "gold", "indices", "crypto")  # what is voted on until the admin picks others

_CURRENCIES = set("USD EUR GBP JPY CHF AUD CAD NZD SEK NOK DKK PLN CZK HUF RON BGN TRY ZAR MXN SGD HKD CNH CNY "
                  "THB INR KRW ILS BRL RUB".split())
_COINS = set("BTC XBT ETH SOL XRP ADA DOGE DOT AVAX LINK LTC BCH BNB TRX MATIC POL SHIB PEPE UNI ATOM NEAR APT ARB OP "
             "SUI TON ETC FIL ICP HBAR XLM XMR ALGO VET AAVE INJ RNDR RENDER TIA SEI WIF BONK FET TAO ENA ONDO JUP "
             "WLD LDO CRV MKR SAND MANA GALA FTM KAS HYPE TRUMP FLOKI ORDI STX RUNE EOS XTZ DASH ZEC NEO COMP SNX".split())
_FUTURES = {
    "indices": "MNQ NQ MES ES M2K RTY MYM YM FDAX FDXM FDXS FESX",
    "gold": "MGC GC",
    "metals": "SIL SI MHG HG PL",
    "oil": "MCL CL QM MNG NG RB HO",
    "bonds": "ZT ZF ZN TN ZB UB",
    "forex": "6E M6E 6B M6B 6J 6A M6A 6C 6S",
    "crypto": "BTC MBT ETH MET",
    "farm": "ZC ZS ZW",
}
_ROOT = {root: market for market, roots in _FUTURES.items() for root in roots.split()}
_NAMES = {name: market for market, names in {
    "gold": "GOLD XAU XAUUSD XAUEUR XAUGBP XAUAUD XAUJPY XAUCHF GOLDSPOT GOLDUSD GOLDMICRO",
    "metals": "SILVER XAG XAGUSD XAGEUR XAGAUD XPTUSD XPDUSD PLATINUM PALLADIUM COPPER XCUUSD",
    "oil": "USOIL UKOIL WTI BRENT USOUSD UKOUSD XTIUSD XBRUSD WTICOUSD BCOUSD CRUDEOIL OILUSD NATGAS NATGASUSD XNGUSD NGAS "
           "SPOTCRUDE USCRUDE UKBRENT SPOTBRENT CRUDE USWTI",
    "indices": "US100 NAS100 NAS100USD USTEC USTECH USTECH100 NDX NDQ NQ100 NASDAQ100 NASDAQ US500 SPX500 SPX500USD SPX "
               "SP500 USA500 US30 US30USD DJ30 WS30 DJI DJIA USA30 WALLSTREET30 US2000 US2000USD RUT RUSSELL2000 GER40 GER30 "
               "DE40 DE30 DE40EUR DE30EUR DAX DAX40 UK100 UK100GBP FTSE FTSE100 FRA40 FR40 FR40EUR CAC40 EU50 EU50EUR EUSTX50 "
               "STOXX50 ESTX50 ESP35 IBEX35 ITA40 SUI20 SMI NETH25 AEX JP225 JPN225 JP225USD NI225 NIKKEI225 HK50 HK33HKD HSI "
               "AUS200 AU200AUD ASX200 CHINA50 CN50 CN50USD SG30SGD VIX",
}.items() for name in names.split()}
_CRYPTO_PLACES = set("BINANCE BINANCEUS COINBASE BITSTAMP KRAKEN BYBIT OKX BITGET KUCOIN MEXC HTX HUOBI BITFINEX GEMINI CRYPTO "
                     "CRYPTOCAP PHEMEX BINGX GATEIO GATE DERIBIT BITMEX UPBIT POLONIEX".split())
_STOCK_PLACES = set("NASDAQ NYSE AMEX ARCA NYSEARCA BATS OTC LSE XETR XETRA FWB EURONEXT MIL BME SIX TSX TSXV ASX HKEX TSE NSE "
                    "BSE OMXSTO OMXCOP OMXHEX GPW BVB VIE WSE".split())
_COMPANIES = set("AAPL MSFT NVDA TSLA AMZN GOOG GOOGL META NFLX AMD INTC AVGO QCOM MU SMCI ARM PLTR COIN MSTR HOOD SOFI PYPL SQ "
                 "SHOP UBER ABNB CRM ORCL ADBE CSCO IBM TSM ASML BABA NIO RIVN LCID F GM BA DIS JPM BAC GS MS V MA WMT COST TGT "
                 "KO PEP MCD SBUX NKE XOM CVX PFE MRNA LLY UNH JNJ GME AMC SNAP RBLX U DKNG CVNA AFRM MARA RIOT SPOT CRWD PANW "
                 "SNOW NET DDOG ZM ROKU T VZ".split())
# A fund on a stock exchange that follows something else: a share by its form, an index or gold by what it does.
_FUNDS = {"SPY": "indices", "QQQ": "indices", "TQQQ": "indices", "SQQQ": "indices", "IWM": "indices", "DIA": "indices", "VOO": "indices",
          "VTI": "indices", "UVXY": "indices", "GLD": "gold", "IAU": "gold", "GDX": "stocks", "SLV": "metals", "USO": "oil", "UNG": "oil",
          "IBIT": "crypto", "FBTC": "crypto", "BITO": "crypto", "ETHA": "crypto", "TLT": "bonds", "DXY": "forex", "USDX": "forex",
          "PAXGUSD": "gold", "PAXGUSDT": "gold", "XAUTUSD": "gold", "XAUTUSDT": "gold", "ARKK": "stocks"}
_QUOTES = ("USDT", "USDC", "BUSD", "FDUSD", "TUSD", "USD", "EUR", "GBP", "JPY", "BTC", "ETH", "PERP")
# What brokers hang on a name: EURUSD.a, EURUSDm, US100.cash, XAUUSD-ECN, BTCUSDT.P, EURUSD_i
_TAIL = re.compile(r"(?:[.\-_#](?:[A-Z]{1,5}\d?|\d{1,2})|[+!#])$")


@dataclass(frozen=True)
class Placed:
    """Where a symbol belongs. Not sure: `market` is only a guess ("" for none), and nothing counts on it."""
    market: str
    sure: bool
    by: str = "name"  # name | answer (someone said so)


def _plain(name: str) -> Optional[str]:
    """The market of a bare ticker whose name says it, or None."""
    if name in _NAMES:
        return _NAMES[name]
    if len(name) == 6 and name[:3] in _CURRENCIES and name[3:] in _CURRENCIES and name[:3] != name[3:]:
        return "forex"
    for quote in _QUOTES:
        if name.endswith(quote) and name[: -len(quote)] in _COINS and name != quote:
            return "crypto"
    return None


def key(symbol: str) -> str:
    """One name per instrument, for the answers people give: no exchange, no contract month, no broker's tail."""
    name = instruments.bare(symbol).replace("/", "").replace(" ", "")
    root = instruments.root(symbol)
    if root:
        return root
    while _TAIL.search(name) and _plain(name) is None and len(name) > 3:
        name = _TAIL.sub("", name)
    return name[:40]


def place(symbol: str, answers: Optional[Mapping[str, str]] = None) -> Placed:
    """Where a symbol belongs. An answer someone gave wins over what the name says."""
    name = key(symbol)
    if answers and name in answers:
        return Placed(answers[name], True, "answer")
    where = (symbol or "").upper().rsplit(":", 1)[0].strip() if ":" in (symbol or "") else ""
    root = instruments.root(symbol)
    if root:
        return Placed(_ROOT.get(root, ""), root in _ROOT)
    if where in _STOCK_PLACES or where.split("_")[0] in _STOCK_PLACES:
        return Placed(_FUNDS[name], False) if name in _FUNDS else Placed("stocks", True)
    if name in _FUNDS:
        return Placed(_FUNDS[name], False)
    found = _plain(name)
    if found is None and name.endswith(("M", "C", "Z", "I", "R")) and _plain(name[:-1]) in ("forex", "gold", "metals"):
        found = _plain(name[:-1])  # EURUSDm, XAUUSDc: a broker's account letter
    if found:
        return Placed(found, True)
    if where in _CRYPTO_PLACES:
        return Placed("crypto", True)
    if name in _COINS and not where:
        return Placed("crypto", name not in ("OP", "NEAR", "LINK", "DASH", "COMP", "UNI", "SAND", "TRUMP", "APT", "DOT"))
    if name in _COMPANIES:
        return Placed("stocks", True)
    return Placed("stocks" if name.isalpha() and len(name) <= 5 else "", False)
