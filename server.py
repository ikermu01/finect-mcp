"""Finect MCP server: mutual funds, ETFs and pension plans from Finect's public pages.

How it works (see GUIDE.md):
  1. Index  -> Finect's official sitemap lists ~50,000 products (ISIN + name in the URL).
  2. Page   -> every public page embeds `window.INITIAL_STATE`, a JSON with all the data.
  3. Tools  -> we trim that huge JSON down to small responses an LLM can use.
"""
import json
import re
import time
import unicodedata
from pathlib import Path
from typing import Annotated, Literal

import httpx
import yfinance as yf
from pypdf import PdfReader
from mcp.server.fastmcp import FastMCP
from pydantic import Field

mcp = FastMCP("mi-finect")

# ---------------------------------------------------------------------------
# STEP 1. Configuration
# ---------------------------------------------------------------------------
BASE = "https://www.finect.com"
# Honest User-Agent with no personal contact; Finect allows these paths in robots.txt.
HEADERS = {"User-Agent": "mi-finect-mcp/0.1 (personal, educational use)"}
SITEMAPS = {  # product type -> (sitemap, folder in the public URL)
    "fund": ("funds.xml", "fondos-inversion"),
    "etf": ("etfs.xml", "etfs"),
    "plan": ("plans.xml", "planes-pensiones"),
}
CACHE_DIR = Path(__file__).parent / ".cache"
INDEX_FILE = CACHE_DIR / "index.json"
INDEX_TTL = 24 * 3600  # the catalog rarely changes: once a day is enough
PAGE_TTL = 600  # product pages change daily: 10 min in memory

# Readable labels for the period codes Finect uses.
PERIODS = {
    "D1": "1 day", "W1": "1 week", "M0": "year to date (YTD)", "M1": "1 month", "M3": "3 months",
    "M6": "6 months", "M12": "1 year", "M24": "2 years", "M36": "3 years", "M48": "4 years",
    "M60": "5 years", "M84": "7 years", "M120": "10 years", "M255": "since inception",
}


def _period_order(code: str) -> int:
    """Sorts periods from shortest to longest: D1 < W1 < M0 < M1 < M3 ... < M255."""
    return {"D": 0, "W": 1, "M": 2}[code[0]] * 1000 + int(code[1:])


def err(msg: str) -> str:
    # Errors are returned as JSON text: the model reads them and can fix its call.
    return json.dumps({"error": msg}, ensure_ascii=False)


def out(data) -> str:
    return json.dumps(data, ensure_ascii=False, indent=1)


# ---------------------------------------------------------------------------
# STEP 2. Product index (to search by name or ISIN)
# ---------------------------------------------------------------------------
def _slug_text(s: str) -> str:
    """'Azvalor_internacional_fi' -> 'azvalor internacional fi' (no accents, lowercase)."""
    s = unicodedata.normalize("NFKD", s.replace("_", " ").replace("-", " "))
    return "".join(c for c in s if not unicodedata.combining(c)).lower()


def load_index() -> list[dict]:
    """Returns [{id, kind, slug, url}, ...]. Uses a 24 h disk cache."""
    if INDEX_FILE.exists() and time.time() - INDEX_FILE.stat().st_mtime < INDEX_TTL:
        return json.loads(INDEX_FILE.read_text(encoding="utf-8"))
    items = []
    with httpx.Client(headers=HEADERS, timeout=60, follow_redirects=True) as c:
        for kind, (xml, folder) in SITEMAPS.items():
            text = c.get(f"{BASE}/v4/bff/sitemap/{xml}").raise_for_status().text
            # URLs look like .../fondos-inversion/ES0112611001-Azvalor_internacional_fi
            for m in re.finditer(rf"<loc>({re.escape(BASE)}/{folder}/([^<-]+)-([^<]+))</loc>", text):
                items.append({"id": m[2], "kind": kind, "slug": m[3], "url": m[1]})
    CACHE_DIR.mkdir(exist_ok=True)
    INDEX_FILE.write_text(json.dumps(items, ensure_ascii=False), encoding="utf-8")
    return items


def resolve(ref: str) -> dict:
    """Accepts an ISIN (or pension plan code) or a Finect URL and returns its index entry."""
    ref = ref.strip()
    m = re.search(r"finect\.com/(?:fondos-inversion|etfs|planes-pensiones)/([^/?#-]+)", ref)
    key = (m[1] if m else ref).upper()
    for it in load_index():
        if it["id"].upper() == key:
            return it
    raise ValueError(f"'{ref}' not found in the Finect catalog. Use finect_search first.")


# ---------------------------------------------------------------------------
# STEP 3. Download a product page and extract window.INITIAL_STATE
# ---------------------------------------------------------------------------
_pages: dict[str, tuple[float, dict]] = {}


def fetch_model(ref: str) -> dict:
    """Returns the product's 'model': the dictionary with all its data."""
    item = resolve(ref)
    hit = _pages.get(item["url"])
    if hit and time.time() - hit[0] < PAGE_TTL:
        return hit[1]
    html = httpx.get(item["url"], headers=HEADERS, timeout=30, follow_redirects=True).raise_for_status().text
    marker = "window.INITIAL_STATE="
    i = html.find(marker)
    if i < 0:
        raise ValueError("The page has no INITIAL_STATE (did Finect change its structure?)")
    # The value is a JSON STRING that contains another JSON: it is decoded twice.
    raw, _ = json.JSONDecoder().raw_decode(html[i + len(marker):])
    state = json.loads(raw) if isinstance(raw, str) else raw
    model = state["fund"]["fund"]["model"]
    _pages[item["url"]] = (time.time(), model)
    return model


# ---------------------------------------------------------------------------
# STEP 4. Tools: what the model will see
# ---------------------------------------------------------------------------
REF_DESC = "ISIN (e.g. ES0112611001), pension plan code (e.g. N5169) or Finect URL"


@mcp.tool()
def finect_search(
    query: Annotated[str, Field(description="Name (or part of it) or ISIN. E.g.: 'azvalor', 'msci world acc', 'IE00B5L8K969'")],
    kind: Annotated[Literal["all", "fund", "etf", "plan"], Field(description="Product type")] = "all",
    limit: Annotated[int, Field(ge=1, le=25)] = 10,
) -> str:
    """Searches Finect for mutual funds, ETFs and pension plans by name or ISIN.
    Use it FIRST to get the ISIN/code that the other tools require. Every word in the
    query must appear in the name. Returns JSON: a list of {id, type, name, url}
    (the name is taken from the URL, so it is approximate; use finect_get_product for the official one)."""
    try:
        words = _slug_text(query).split()
        if not words:
            return err("Empty query")
        scored = []
        for it in load_index():
            if kind != "all" and it["kind"] != kind:
                continue
            text = _slug_text(it["slug"])
            if it["id"].lower() == query.strip().lower():
                scored.append((0, it))  # exact ISIN: first
            elif all(w in text for w in words):
                scored.append((len(text), it))  # shorter = closer to the query
        scored.sort(key=lambda x: x[0])
        res = [
            {"id": it["id"], "type": it["kind"], "name": it["slug"].replace("_", " "), "url": it["url"]}
            for _, it in scored[:limit]
        ]
        return out({"total_matches": len(scored), "results": res})
    except Exception as e:
        return err(str(e))


@mcp.tool()
def finect_get_product(ref: Annotated[str, Field(description=REF_DESC)]) -> str:
    """Summary of a fund, ETF or pension plan: official name, management company, category,
    latest price (NAV) and daily change, assets under management, SRRI risk (1-7),
    ratings (Morningstar and Finect), fees, minimum investment
    and number of subscribers/reviews. Does NOT include returns (use finect_get_profitability). For risk
    ratios use finect_get_ratios; for holdings, finect_get_portfolio."""
    try:
        m = fetch_model(ref)
        q = m.get("lastQuote") or {}
        return out({
            "name": m["name"], "type": m["subtype"], "isin": m.get("isin"),
            "url": resolve(ref)["url"],
            "management_company": (m.get("managementCompany") or {}).get("name"),
            "category": (m.get("category") or {}).get("name"),
            "currency": (m.get("currency") or {}).get("code"),
            "last_price": {"date": (q.get("datetime") or "")[:10], "price": q.get("price"),
                           "change_pct": q.get("percentChange")},
            "total_net_assets": m.get("totalNetAsset"),
            "srri_risk_1_to_7": m.get("srri"),
            "ratings": {r["provider"]: r["value"] for r in m.get("ratings") or []},
            "commission": m.get("commission"), "min_investment": m.get("minInvestment"),
            "social": {k: v.get("total") if isinstance(v, dict) else v
                       for k, v in (m.get("socialStats") or {}).items() if k != "tags"},
            "description": m.get("description"),
        })
    except Exception as e:
        return err(str(e))


@mcp.tool()
def finect_get_profitability(
    ref: Annotated[str, Field(description=REF_DESC)],
    quarters: Annotated[bool, Field(description="Also include returns by quarter")] = False,
) -> str:
    """Returns of a product by PERIOD (1 day, 1 week, YTD, 1 month ... since inception;
    cumulative and annualized) and by calendar YEAR (e.g. 2023, 2024, 2025 and the current year
    to date). With quarters=true it adds the return of each quarter. All values in %. This is what
    you should use to compare a fund's performance year by year."""
    try:
        m = fetch_model(ref)
        perf = (m.get("stats") or {}).get("performance", {})
        periods = perf.get("periods", [])
        ordered = sorted(periods, key=lambda p: _period_order(p["period"]))
        by_year = {str(x["year"]): round(x["value"], 2) for x in perf.get("quarters", []) if x["period"] == "M12"}
        ytd = next((p for p in periods if p["period"] == "M0" and p["type"] == "accumulated"), None)
        if ytd:  # the current year is not in 'quarters': it comes from the YTD value
            by_year[ytd["date"][:4] + " (YTD)"] = round(ytd["value"], 2)
        res = {
            "name": m["name"],
            "as_of": periods[0]["date"][:10] if periods else None,
            "by_period_pct": {
                kind: {PERIODS.get(p["period"], p["period"]): round(p["value"], 2) for p in ordered if p["type"] == kind}
                for kind in ("accumulated", "annualized")
            },
            "by_year_pct": by_year,
        }
        if quarters:
            res["by_quarter_pct"] = {f'{x["year"]}-Q{x["quarter"]}': round(x["value"], 2)
                                     for x in perf.get("quarters", []) if x["period"] == "M3"}
        return out(res)
    except Exception as e:
        return err(str(e))


DOWNLOAD_DIR = Path(__file__).parent / "downloads"
MAX_PDF_BYTES = 25 * 1024 * 1024


_tickers: dict[str, str | None] = {}


def yahoo_ticker(isin: str) -> str | None:
    """ISIN -> Yahoo Finance ticker (None if Yahoo doesn't know it). Cached in memory."""
    if isin not in _tickers:
        quotes = yf.Search(isin, max_results=5).quotes
        _tickers[isin] = quotes[0]["symbol"] if quotes else None
    return _tickers[isin]


@mcp.tool()
def finect_get_price_history(
    ref: Annotated[str, Field(description=REF_DESC)],
    start: Annotated[str | None, Field(description="Start date YYYY-MM-DD. Default: 1 year ago")] = None,
    end: Annotated[str | None, Field(description="End date YYYY-MM-DD (inclusive). Default: today")] = None,
    frequency: Annotated[Literal["daily", "weekly", "monthly"], Field(description="Granularity of the series")] = "daily",
) -> str:
    """DAY-BY-DAY price (NAV/close) of a fund or ETF over a given period, plus a
    summary (first, last, minimum, maximum, % change). Finect doesn't publish this history,
    so it is fetched from Yahoo Finance by searching for the ISIN (the response shows `source` and
    `ticker`) and checked against Finect's latest price (`matches_finect_last_price`). Max 500 points:
    for long ranges use frequency='weekly' or 'monthly'. Not available for pension plans
    or products Yahoo doesn't have. ETF prices may come in a different currency/market than
    Finect's: check `currency`."""
    try:
        m = fetch_model(ref)
        item = resolve(ref)
        isin = m.get("isin") or item["id"]
        if item["kind"] == "plan":
            return err("Pension plans have no public daily history; use finect_get_profitability (returns in %).")
        ticker = yahoo_ticker(isin)
        if not ticker:
            return err(f"Yahoo Finance doesn't have ISIN {isin}; use finect_get_profitability (returns in %).")
        t = yf.Ticker(ticker)
        end_d = end or time.strftime("%Y-%m-%d")
        start_d = start or time.strftime("%Y-%m-%d", time.localtime(time.time() - 365 * 86400))
        # Yahoo treats 'end' as exclusive: add one day to include it.
        end_excl = (time.strftime("%Y-%m-%d", time.localtime(time.mktime(time.strptime(end_d, "%Y-%m-%d")) + 86400)))
        h = t.history(start=start_d, end=end_excl, auto_adjust=False)["Close"].dropna()
        if h.empty:
            return err(f"No data between {start_d} and {end_d}")
        if frequency != "daily":
            h = h.resample("W" if frequency == "weekly" else "ME").last().dropna()
        h.index = h.index.strftime("%Y-%m-%d")
        truncated = len(h) > 500
        h = h.tail(500)
        first, last = float(h.iloc[0]), float(h.iloc[-1])
        fin_price = (m.get("lastQuote") or {}).get("price")
        return out({
            "name": m["name"], "source": "Yahoo Finance", "ticker": ticker,
            "currency": (t.history_metadata or {}).get("currency"), "frequency": frequency,
            "summary": {
                "from": h.index[0], "to": h.index[-1], "points": len(h),
                "first": round(first, 4), "last": round(last, 4),
                "min": {"date": h.idxmin(), "price": round(float(h.min()), 4)},
                "max": {"date": h.idxmax(), "price": round(float(h.max()), 4)},
                "change_pct": round((last / first - 1) * 100, 2),
            },
            "matches_finect_last_price": (None if fin_price is None
                                          else abs(float(h.iloc[-1]) - fin_price) / fin_price < 0.005),
            "truncated_to_last_500": truncated,
            "prices": {d: round(float(v), 4) for d, v in h.items()},
        })
    except Exception as e:
        return err(str(e))


@mcp.tool()
def finect_get_documents(
    ref: Annotated[str, Field(description=REF_DESC)],
    download: Annotated[str | None, Field(description=(
        "ONLY if the user explicitly asks to download: text of the document type to fetch "
        "(e.g. 'KID', 'KIID', 'Prospectus', 'AnnualReport', 'SemiannualReport'). "
        "If omitted, documents are only listed."))] = None,
    max_chars: Annotated[int, Field(ge=1000, le=100000, description=(
        "With download: maximum number of text characters to return (default 20000)."))] = 20000,
) -> str:
    """Lists a product's official documents (prospectus, KID/KIID, annual and semi-annual reports):
    type, effective date, language, format and link. The KID/KIID is the key one for costs and risk.
    With `download` it saves ONE PDF document to the local `downloads/` folder and returns its path
    (`saved_to`) and EXTRACTS ITS TEXT (`text`, up to `max_chars`; `text_truncated` says whether it was cut),
    so you can answer with the document's contents (costs, risk, investment
    policy). If `text` is empty, the PDF is a scanned image (no extractable text).
    IMPORTANT: use `download` only when the user has explicitly asked for it in
    this conversation; never to download several documents or 'just in case'."""
    try:
        m = fetch_model(ref)
        docs = sorted(m.get("documents") or [], key=lambda d: d.get("effective") or "", reverse=True)
        listing = [
            {"type": d["type"], "effective": (d.get("effective") or "")[:10],
             "updated": (d.get("updated") or "")[:10], "language": d.get("language"),
             "format": d.get("format"), "url": d.get("url")} for d in docs]
        if not download:
            return out({"name": m["name"], "documents": listing})

        # --- download on request: a single document, the most recent one that matches ---
        wanted = download.strip().lower()
        doc = next((d for d in docs if wanted in d["type"].lower()), None)
        if not doc or not doc.get("url"):
            return err(f"No document matches '{download}'. Available types: "
                       f"{[d['type'] for d in docs]}")
        r = httpx.get(doc["url"], headers=HEADERS, timeout=60, follow_redirects=True)
        r.raise_for_status()
        if not r.content.startswith(b"%PDF"):
            return err("The response is not a PDF (the link may require a session or consent). "
                       f"Open it in your browser: {doc['url']}")
        if len(r.content) > MAX_PDF_BYTES:
            return err("The PDF is larger than 25 MB; download it manually: " + doc["url"])
        DOWNLOAD_DIR.mkdir(exist_ok=True)
        # safe name: only letters/numbers/underscores (the text comes from an external website)
        safe = lambda t: re.sub(r"[^A-Za-z0-9]+", "_", t).strip("_")
        path = DOWNLOAD_DIR / f"{resolve(ref)['id']}_{safe(doc['type'])}_{(doc.get('effective') or '')[:10]}.pdf"
        path.write_bytes(r.content)
        reader = PdfReader(path)
        text = "\n".join((pg.extract_text() or "") for pg in reader.pages).strip()
        return out({"name": m["name"], "saved_to": str(path), "type": doc["type"],
                    "effective": (doc.get("effective") or "")[:10], "size_kb": round(len(r.content) / 1024),
                    "pages": len(reader.pages), "text_truncated": len(text) > max_chars,
                    "text": text[:max_chars]})
    except Exception as e:
        return err(str(e))


@mcp.tool()
def finect_get_ratios(ref: Annotated[str, Field(description=REF_DESC)]) -> str:
    """ALL the risk/return ratios Finect publishes for a product, by horizon:
    12 months (M12), 3 years (M36), 5 years (M60) and 10 years (M120). Currently: standardDeviation
    (volatility, %), maxDrawdown (%), sharpeRatio, alpha, beta, correlation,
    r2, trackingError and informationRatio (relative to its benchmark), plus the
    ESG score (1-5 according to Finect). Pension plans only have volatility, max
    drawdown and Sharpe. Returns {ratio: {"M12": v, "M36": v, ...}}; if a horizon is missing,
    the product doesn't have enough history. The SRRI is in finect_get_product."""
    try:
        m = fetch_model(ref)
        stats = m.get("stats") or {}
        # Generic: any 'stats' entry that is a list of {period, value, date}.
        series = {k: v for k, v in stats.items()
                  if isinstance(v, list) and v and isinstance(v[0], dict) and "period" in v[0]}
        ratios = {k: {x["period"]: x["value"] for x in sorted(v, key=lambda x: _period_order(x["period"]))}
                  for k, v in series.items()}
        date = next((x["date"][:10] for v in series.values() for x in v if x.get("date")), None)
        return out({"name": m["name"], "as_of": date, "esg_score": (stats.get("ESG") or {}).get("score"),
                    "ratios": ratios})
    except Exception as e:
        return err(str(e))


@mcp.tool()
def finect_get_portfolio(ref: Annotated[str, Field(description=REF_DESC)]) -> str:
    """Composition of a product: top 10 holdings (name and weight %), and breakdown by
    asset type, market cap, region and sector (% long/short). The portfolio date
    may be months old: it is reported in 'holdings_date'."""
    try:
        m = fetch_model(ref)
        pf = m.get("portfolio") or {}
        breakdown = {}
        for b in m.get("breakdown") or []:
            breakdown[b["type"]] = [
                {"name": i.get("drawer"), "long_pct": round(i["values"].get("long", 0), 2),
                 "short_pct": round(i["values"].get("short", 0), 2)}
                for i in b.get("items", []) if i.get("values", {}).get("long") or i.get("values", {}).get("short")
            ]
        return out({
            "name": m["name"], "holdings_date": (pf.get("date") or "")[:10],
            "top_holdings": [{"name": h["name"], "weight_pct": h["weight"]} for h in pf.get("holdings", [])],
            "breakdown": breakdown,
        })
    except Exception as e:
        return err(str(e))


if __name__ == "__main__":
    mcp.run()  # stdio transport: the client (Claude) launches this process and talks over stdin/stdout
