# Guía: cómo se construyó `finect-mcp`

Este documento explica **por qué** el servidor está hecho así, para quien quiera entenderlo o adaptarlo a otra web.
Para instalarlo y usarlo, mira el [README](README.md).

Un MCP (Model Context Protocol) es un **programa pequeño que el cliente (Claude, OpenCode…) lanza y al que le hace preguntas**.
Tú defines *tools* (funciones con nombre, descripción y parámetros) y el modelo decide cuándo llamarlas.

## Paso 0 · Investigar la fuente (lo más importante)
Antes de programar hay que ver *cómo entrega Finect sus datos*. Orden de preferencia:

| Opción | Estado en Finect |
|---|---|
| API oficial documentada | No hay |
| JSON embebido en la página | **Sí: `window.INITIAL_STATE`** ← la usamos |
| Rascar HTML con selectores CSS | Frágil: clases tipo `partials__Value-sc-1jat1tl-7` cambian solas |
| Adivinar endpoints internos | Descartado: no documentados y no sabemos si están permitidos |

Además se lee `robots.txt`: permite `/fondos-inversion`, `/etfs`, `/planes-pensiones` y el sitemap,
pero **excluye `/acciones/`**. Por eso este MCP no cubre acciones (para eso está `yahoo-finance-mcp`).

## Paso 1 · Índice de productos (`load_index`)
Una ficha se pide por URL: `/fondos-inversion/ES0112611001-Azvalor_internacional_fi`.
Para que el usuario pueda decir "azvalor" en lugar del ISIN, usamos el **sitemap oficial**
(`/v4/bff/sitemap/funds.xml`, `etfs.xml`, `plans.xml`, unas 50.000 URLs). Sacamos ISIN y nombre
de cada URL con una regex y lo guardamos 24 h en `.cache/index.json`. La búsqueda es 100 % local.

## Paso 2 · Leer una ficha (`fetch_model`)
La página trae `window.INITIAL_STATE=` con un **string JSON que contiene otro JSON**
(doble codificación). Se extrae con `raw_decode` y se hace `json.loads` otra vez.
Los datos están en `state["fund"]["fund"]["model"]` y la estructura es la misma para fondos, ETFs y planes.
Caché en memoria de 10 min para no repetir peticiones.

## Paso 3 · Diseñar las tools
- Una tool es una función Python con `@mcp.tool()`. **Lo que el modelo "ve" es la docstring y los
  tipos**, así que la docstring explica *cuándo usarla, qué devuelve y en qué unidades*.
- El JSON original pesa unos 490 KB. Devolverlo entero gastaría el contexto del modelo, así que
  **se recorta y renombra** a lo útil.
- Los errores se devuelven como texto `{"error": ...}` en lugar de lanzar excepciones: el modelo
  los lee y corrige la llamada.
- Finect no publica el histórico diario de precios, así que `finect_get_price_history` lo pide a
  Yahoo Finance buscando por ISIN y lo contrasta con el último precio de Finect.
- `finect_get_documents` solo descarga un PDF si el usuario lo pide explícitamente, y sanea el
  nombre del archivo porque viene de una web externa.

## Paso 4 · Si Finect cambia su web
Todo depende de un único punto: `fetch_model`. Si deja de existir `INITIAL_STATE`, avisará con
"no trae INITIAL_STATE" y solo habrá que adaptar esa función.
