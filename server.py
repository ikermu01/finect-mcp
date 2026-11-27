"""Mi MCP de Finect: fondos, ETFs y planes de pensiones a partir de las páginas públicas.

Cómo funciona (ver GUIA.md):
  1. Índice  -> el sitemap oficial de Finect lista ~50.000 productos (ISIN + nombre en la URL).
  2. Ficha   -> cada página pública embebe `window.INITIAL_STATE`, un JSON con todos los datos.
  3. Tools   -> recortamos ese JSON enorme a respuestas pequeñas que un LLM pueda usar.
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
# PASO 1. Configuración
# ---------------------------------------------------------------------------
BASE = "https://www.finect.com"
# User-Agent honesto y con contacto genérico; Finect permite estas rutas en robots.txt.
HEADERS = {"User-Agent": "mi-finect-mcp/0.1 (uso personal, educativo)"}
SITEMAPS = {  # tipo de producto -> (sitemap, carpeta de la URL pública)
    "fund": ("funds.xml", "fondos-inversion"),
    "etf": ("etfs.xml", "etfs"),
    "plan": ("plans.xml", "planes-pensiones"),
}
CACHE_DIR = Path(__file__).parent / ".cache"
INDEX_FILE = CACHE_DIR / "index.json"
INDEX_TTL = 24 * 3600  # el catálogo cambia poco: 1 vez al día basta
PAGE_TTL = 600  # las fichas cambian a diario: 10 min en memoria

# Etiquetas legibles para los códigos de periodo que usa Finect.
PERIODS = {
    "D1": "1 día", "W1": "1 semana", "M0": "en el año (YTD)", "M1": "1 mes", "M3": "3 meses",
    "M6": "6 meses", "M12": "1 año", "M24": "2 años", "M36": "3 años", "M48": "4 años",
    "M60": "5 años", "M84": "7 años", "M120": "10 años", "M255": "desde inicio",
}


def _period_order(code: str) -> int:
    """Ordena periodos de menor a mayor: D1 < W1 < M0 < M1 < M3 ... < M255."""
    return {"D": 0, "W": 1, "M": 2}[code[0]] * 1000 + int(code[1:])


def err(msg: str) -> str:
    # Los errores se devuelven como texto JSON: el modelo los lee y puede corregir la llamada.
    return json.dumps({"error": msg}, ensure_ascii=False)


def out(data) -> str:
    return json.dumps(data, ensure_ascii=False, indent=1)


# ---------------------------------------------------------------------------
# PASO 2. Índice de productos (para buscar por nombre o ISIN)
# ---------------------------------------------------------------------------
def _slug_text(s: str) -> str:
    """'Azvalor_internacional_fi' -> 'azvalor internacional fi' (sin tildes, minúsculas)."""
    s = unicodedata.normalize("NFKD", s.replace("_", " ").replace("-", " "))
    return "".join(c for c in s if not unicodedata.combining(c)).lower()


def load_index() -> list[dict]:
    """Devuelve [{id, kind, slug, url}, ...]. Usa caché en disco de 24 h."""
    if INDEX_FILE.exists() and time.time() - INDEX_FILE.stat().st_mtime < INDEX_TTL:
        return json.loads(INDEX_FILE.read_text(encoding="utf-8"))
    items = []
    with httpx.Client(headers=HEADERS, timeout=60, follow_redirects=True) as c:
        for kind, (xml, folder) in SITEMAPS.items():
            text = c.get(f"{BASE}/v4/bff/sitemap/{xml}").raise_for_status().text
            # Las URLs son del tipo .../fondos-inversion/ES0112611001-Azvalor_internacional_fi
            for m in re.finditer(rf"<loc>({re.escape(BASE)}/{folder}/([^<-]+)-([^<]+))</loc>", text):
                items.append({"id": m[2], "kind": kind, "slug": m[3], "url": m[1]})
    CACHE_DIR.mkdir(exist_ok=True)
    INDEX_FILE.write_text(json.dumps(items, ensure_ascii=False), encoding="utf-8")
    return items


def resolve(ref: str) -> dict:
    """Acepta ISIN (o código de plan), o URL de Finect, y devuelve su entrada del índice."""
    ref = ref.strip()
    m = re.search(r"finect\.com/(?:fondos-inversion|etfs|planes-pensiones)/([^/?#-]+)", ref)
    key = (m[1] if m else ref).upper()
    for it in load_index():
        if it["id"].upper() == key:
            return it
    raise ValueError(f"No encuentro '{ref}' en el catálogo de Finect. Usa finect_search primero.")


# ---------------------------------------------------------------------------
# PASO 3. Descargar una ficha y extraer window.INITIAL_STATE
# ---------------------------------------------------------------------------
_pages: dict[str, tuple[float, dict]] = {}


def fetch_model(ref: str) -> dict:
    """Devuelve el 'model' del producto: el diccionario con todos sus datos."""
    item = resolve(ref)
    hit = _pages.get(item["url"])
    if hit and time.time() - hit[0] < PAGE_TTL:
        return hit[1]
    html = httpx.get(item["url"], headers=HEADERS, timeout=30, follow_redirects=True).raise_for_status().text
    marker = "window.INITIAL_STATE="
    i = html.find(marker)
    if i < 0:
        raise ValueError("La página no trae INITIAL_STATE (¿Finect cambió su estructura?)")
    # El valor es un STRING JSON que contiene otro JSON: se decodifica dos veces.
    raw, _ = json.JSONDecoder().raw_decode(html[i + len(marker):])
    state = json.loads(raw) if isinstance(raw, str) else raw
    model = state["fund"]["fund"]["model"]
    _pages[item["url"]] = (time.time(), model)
    return model


# ---------------------------------------------------------------------------
# PASO 4. Tools: lo que verá el modelo
# ---------------------------------------------------------------------------
REF_DESC = "ISIN (p. ej. ES0112611001), código de plan de pensiones (p. ej. N5169) o URL de Finect"


@mcp.tool()
def finect_search(
    query: Annotated[str, Field(description="Nombre (o parte) o ISIN. Ej: 'azvalor', 'msci world acc', 'IE00B5L8K969'")],
    kind: Annotated[Literal["all", "fund", "etf", "plan"], Field(description="Tipo de producto")] = "all",
    limit: Annotated[int, Field(ge=1, le=25)] = 10,
) -> str:
    """Busca fondos de inversión, ETFs y planes de pensiones en Finect por nombre o ISIN.
    Úsala PRIMERO para obtener el ISIN/código que piden las demás tools. Todas las palabras
    de la consulta deben aparecer en el nombre. Devuelve JSON: lista de {id, type, name, url}
    (el nombre sale de la URL, por eso es aproximado; usa finect_get_product para el oficial)."""
    try:
        words = _slug_text(query).split()
        if not words:
            return err("Consulta vacía")
        scored = []
        for it in load_index():
            if kind != "all" and it["kind"] != kind:
                continue
            text = _slug_text(it["slug"])
            if it["id"].lower() == query.strip().lower():
                scored.append((0, it))  # ISIN exacto: primero
            elif all(w in text for w in words):
                scored.append((len(text), it))  # más corto = más parecido a la consulta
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
    """Resumen de un fondo, ETF o plan de pensiones: nombre oficial, gestora, categoría,
    último precio (valor liquidativo) y variación diaria, patrimonio, riesgo SRRI (1-7),
    valoraciones (Morningstar y Finect), comisión, inversión mínima
    y nº de suscriptores/opiniones. NO incluye rentabilidades (usa finect_get_profitability). Para ratios de riesgo usa finect_get_ratios; para cartera,
    finect_get_portfolio."""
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
    quarters: Annotated[bool, Field(description="Incluir también rentabilidad por trimestres")] = False,
) -> str:
    """Rentabilidad de un producto por PERIODOS (1 día, 1 semana, YTD, 1 mes ... desde inicio;
    acumulada y anualizada) y por AÑOS naturales (p. ej. 2023, 2024, 2025 y el año en curso hasta
    hoy). Con quarters=true añade la rentabilidad de cada trimestre. Todo en %. Es lo que debes
    usar para comparar la evolución de un fondo año a año."""
    try:
        m = fetch_model(ref)
        perf = (m.get("stats") or {}).get("performance", {})
        periods = perf.get("periods", [])
        ordered = sorted(periods, key=lambda p: _period_order(p["period"]))
        by_year = {str(x["year"]): round(x["value"], 2) for x in perf.get("quarters", []) if x["period"] == "M12"}
        ytd = next((p for p in periods if p["period"] == "M0" and p["type"] == "accumulated"), None)
        if ytd:  # el año en curso no está en 'quarters': sale del YTD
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
            res["by_quarter_pct"] = {f'{x["year"]}-T{x["quarter"]}': round(x["value"], 2)
                                     for x in perf.get("quarters", []) if x["period"] == "M3"}
        return out(res)
    except Exception as e:
        return err(str(e))


DOWNLOAD_DIR = Path(__file__).parent / "downloads"
MAX_PDF_BYTES = 25 * 1024 * 1024


_tickers: dict[str, str | None] = {}


def yahoo_ticker(isin: str) -> str | None:
    """ISIN -> ticker de Yahoo Finance (None si Yahoo no lo conoce). Cacheado en memoria."""
    if isin not in _tickers:
        quotes = yf.Search(isin, max_results=5).quotes
        _tickers[isin] = quotes[0]["symbol"] if quotes else None
    return _tickers[isin]


@mcp.tool()
def finect_get_price_history(
    ref: Annotated[str, Field(description=REF_DESC)],
    start: Annotated[str | None, Field(description="Fecha inicio YYYY-MM-DD. Por defecto: hace 1 año")] = None,
    end: Annotated[str | None, Field(description="Fecha fin YYYY-MM-DD (incluida). Por defecto: hoy")] = None,
    frequency: Annotated[Literal["daily", "weekly", "monthly"], Field(description="Granularidad de la serie")] = "daily",
) -> str:
    """Precio (valor liquidativo/cierre) DÍA A DÍA de un fondo o ETF en un periodo concreto, más un
    resumen (primero, último, mínimo, máximo, variación %). Finect no publica este histórico, así
    que se obtiene de Yahoo Finance buscando por ISIN (la respuesta indica `source` y `ticker`) y
    se contrasta con el último precio de Finect (`matches_finect_last_price`). Máx. 500 puntos:
    para rangos largos usa frequency='weekly' o 'monthly'. No disponible para planes de pensiones
    ni productos que Yahoo no tenga. El precio de ETFs puede venir en otra moneda/mercado que
    el de Finect: mira `currency`."""
    try:
        m = fetch_model(ref)
        item = resolve(ref)
        isin = m.get("isin") or item["id"]
        if item["kind"] == "plan":
            return err("Los planes de pensiones no tienen histórico diario público; usa finect_get_profitability (rentabilidades en %).")
        ticker = yahoo_ticker(isin)
        if not ticker:
            return err(f"Yahoo Finance no tiene el ISIN {isin}; usa finect_get_profitability (rentabilidades en %).")
        t = yf.Ticker(ticker)
        end_d = end or time.strftime("%Y-%m-%d")
        start_d = start or time.strftime("%Y-%m-%d", time.localtime(time.time() - 365 * 86400))
        # Yahoo trata 'end' como exclusivo: sumamos un día para incluirlo.
        end_excl = (time.strftime("%Y-%m-%d", time.localtime(time.mktime(time.strptime(end_d, "%Y-%m-%d")) + 86400)))
        h = t.history(start=start_d, end=end_excl, auto_adjust=False)["Close"].dropna()
        if h.empty:
            return err(f"Sin datos entre {start_d} y {end_d}")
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
        "SOLO si el usuario pide descargar explícitamente: texto del tipo de documento a bajar "
        "(p. ej. 'KID', 'KIID', 'Prospectus', 'AnnualReport', 'SemiannualReport'). "
        "Si se omite, solo se listan los documentos."))] = None,
    max_chars: Annotated[int, Field(ge=1000, le=100000, description=(
        "Con download: máximo de caracteres de texto a devolver (por defecto 20000)."))] = 20000,
) -> str:
    """Lista los documentos oficiales de un producto (folleto, KID/KIID, informe anual y semestral):
    tipo, fecha de vigencia, idioma, formato y enlace. El KID/KIID es el clave en costes y riesgo.
    Con `download` guarda UN documento PDF en la carpeta local `downloads/` y devuelve su ruta
    (`saved_to`) y EXTRAE SU TEXTO (`text`, hasta `max_chars`; `text_truncated` indica si se cortó),
    de modo que puedes responder con el contenido del documento (costes, riesgo, política de
    inversión). Si `text` viene vacío el PDF es una imagen escaneada (sin texto extraíble).
    IMPORTANTE: usa `download` únicamente cuando el usuario lo haya pedido de forma explícita en
    esta conversación; nunca para descargar varios documentos o 'por si acaso'."""
    try:
        m = fetch_model(ref)
        docs = sorted(m.get("documents") or [], key=lambda d: d.get("effective") or "", reverse=True)
        listing = [
            {"type": d["type"], "effective": (d.get("effective") or "")[:10],
             "updated": (d.get("updated") or "")[:10], "language": d.get("language"),
             "format": d.get("format"), "url": d.get("url")} for d in docs]
        if not download:
            return out({"name": m["name"], "documents": listing})

        # --- descarga a petición: un único documento, el más reciente que coincida ---
        wanted = download.strip().lower()
        doc = next((d for d in docs if wanted in d["type"].lower()), None)
        if not doc or not doc.get("url"):
            return err(f"No hay documento que coincida con '{download}'. Tipos disponibles: "
                       f"{[d['type'] for d in docs]}")
        r = httpx.get(doc["url"], headers=HEADERS, timeout=60, follow_redirects=True)
        r.raise_for_status()
        if not r.content.startswith(b"%PDF"):
            return err("La respuesta no es un PDF (el enlace puede requerir sesión o consentimiento). "
                       f"Ábrelo en el navegador: {doc['url']}")
        if len(r.content) > MAX_PDF_BYTES:
            return err("El PDF supera 25 MB; descárgalo manualmente: " + doc["url"])
        DOWNLOAD_DIR.mkdir(exist_ok=True)
        # nombre seguro: solo letras/números/guiones (el texto viene de una web externa)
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
    """TODOS los ratios de riesgo/rentabilidad que Finect publica de un producto, por horizonte:
    12 meses (M12), 3 años (M36), 5 años (M60) y 10 años (M120). Hoy son: standardDeviation
    (volatilidad, %), maxDrawdown (máxima caída, %), sharpeRatio, alpha, beta, correlation,
    r2, trackingError e informationRatio (respecto a su índice de referencia), más la
    puntuación ESG (1-5 según Finect). Los planes de pensiones solo traen volatilidad, caída
    máxima y Sharpe. Devuelve {ratio: {"M12": v, "M36": v, ...}}; si un horizonte no aparece,
    el producto no tiene histórico suficiente. El SRRI está en finect_get_product."""
    try:
        m = fetch_model(ref)
        stats = m.get("stats") or {}
        # Genérico: cualquier entrada de 'stats' que sea una lista de {period, value, date}.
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
    """Composición de un producto: 10 mayores posiciones (nombre y peso %), y distribución por
    tipo de activo, capitalización, región y sector (% en largo/corto). La fecha de la cartera
    puede tener meses de antigüedad: se informa en 'holdings_date'."""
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
    mcp.run()  # transporte stdio: el cliente (Claude) lanza este proceso y habla por stdin/stdout
