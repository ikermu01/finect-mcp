# Guía: cómo se construyó `mi-finect`

Un MCP (Model Context Protocol) es un **programa pequeño que Claude lanza y al que le hace preguntas**.
Tú defines *tools* (funciones con nombre + descripción + parámetros); Claude decide cuándo llamarlas.

## Paso 0 · Investigar la fuente (lo más importante)
Antes de programar se mira *cómo entrega Finect sus datos*. Orden de preferencia:

| Opción | Estado en Finect |
|---|---|
| API oficial documentada | No hay |
| JSON embebido en la página | **Sí: `window.INITIAL_STATE`** ← la usamos |
| Rascar HTML con selectores CSS | Frágil: clases tipo `partials__Value-sc-1jat1tl-7` cambian solas |
| Adivinar endpoints internos | Descartado: no documentados y no sabemos si están permitidos |

Además se lee `robots.txt`: permite `/fondos-inversion`, `/etfs`, `/planes-pensiones` y el sitemap;
**excluye `/acciones/`**, por eso este MCP no cubre acciones (para eso está `mi-yahoo-finance`).

## Paso 1 · Estructura del proyecto
```
mi-finect/
  pyproject.toml   dependencias (mcp, httpx, pypdf, yfinance)
  server.py        todo el servidor
  test_mcp.py      cliente de prueba por protocolo real
```
`uv sync` crea el entorno. Mismo stack que `mi-yahoo-finance`.

## Paso 2 · Índice de productos (`load_index`)
Una ficha se pide por URL: `/fondos-inversion/ES0112611001-Azvalor_internacional_fi`.
Para que el usuario pueda decir "azvalor" y no el ISIN, usamos el **sitemap oficial**
(`/v4/bff/sitemap/funds.xml`, `etfs.xml`, `plans.xml`, ~50.000 URLs). Sacamos ISIN + nombre
de cada URL con una regex y lo guardamos 24 h en `.cache/index.json`. Búsqueda 100 % local.

## Paso 3 · Leer una ficha (`fetch_model`)
La página trae `window.INITIAL_STATE=` con un **string JSON que contiene otro JSON**
(doble codificación). Se extrae con `raw_decode` y se hace `json.loads` otra vez.
Los datos están en `state["fund"]["fund"]["model"]` y valen igual para fondos, ETFs y planes.
Caché en memoria de 10 min para no repetir peticiones.

## Paso 4 · Las tools
Una tool = función Python con `@mcp.tool()`. **Lo que el modelo "ve" es la docstring y los
tipos**, así que la docstring explica *cuándo usarla, qué devuelve y las unidades*.

| Tool | Para qué |
|---|---|
| `finect_search` | nombre/ISIN → identificadores (siempre el primer paso) |
| `finect_get_product` | resumen: precio, riesgo, valoraciones, comisión |
| `finect_get_profitability` | rentabilidad por periodos y por años (y trimestres opcional) |
| `finect_get_price_history` | precio día a día en un rango (fuente: Yahoo por ISIN, contrastado con Finect) |
| `finect_get_documents` | folleto, KID/KIID, informes: lista y enlaces; con `download="KID"` baja ese PDF a `downloads/` y devuelve su texto (solo a petición) |
| `finect_get_ratios` | volatilidad, Sharpe, caída máxima, alpha, beta… todos los publicados (9) a 12 meses, 3, 5 y 10 años |
| `finect_get_portfolio` | 10 mayores posiciones y distribución |

Decisiones de diseño: el JSON original pesa ~490 KB; devolverlo entero gastaría el contexto del
modelo, así que **recortamos y renombramos** a lo útil. Los errores se devuelven como texto
`{"error": ...}` para que el modelo los lea y rectifique, en lugar de reventar.

## Paso 5 · Probar sin Claude
`uv run python test_mcp.py` arranca el servidor por **stdio** (Claude lo hace igual: lanza el
proceso y habla por stdin/stdout) y llama a las tools. Si esto funciona, Claude también podrá.

## Paso 5b · Probar con el Inspector
```
npx @modelcontextprotocol/inspector uv --directory /ruta/a/finect-mcp run server.py
```
Abre la URL con `?MCP_PROXY_AUTH_TOKEN=...` que imprime. Transport: STDIO, pulsa Connect,
pestaña Tools > List Tools, elige una y rellena `ref` (p. ej. `ES0112611001`) o `query`.

## Paso 6 · Conectarlo a Claude Code
```
claude mcp add finect -s user -- uv --directory /ruta/a/finect-mcp run server.py
```
Reinicia la sesión y prueba: *"Compara Azvalor Internacional con un ETF MSCI World"*.

## Límites a conocer
- **Datos con retraso**: precio = último valor liquidativo (diario), no tiempo real.
- **Cartera antigua**: `holdings_date` puede tener meses (en la prueba: 2025-06-30).
- **Dependes de la estructura interna** de Finect: si cambian `INITIAL_STATE`, `fetch_model`
  avisará ("no trae INITIAL_STATE") y habrá que adaptar ese único punto.
- Uso personal y con caché; no lo uses para extracciones masivas. Revisa los términos de Finect.
- Información, no asesoramiento financiero.
