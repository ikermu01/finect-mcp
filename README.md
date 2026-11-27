# finect-mcp

Servidor **MCP** (Model Context Protocol) que permite a Claude u otro cliente MCP consultar datos públicos de **[Finect](https://www.finect.com)**: fondos de inversión, ETFs y planes de pensiones.

> Proyecto educativo y no oficial. No tiene relación con Finect. Ofrece información, no asesoramiento financiero.

## Qué puede hacer

| Tool | Para qué sirve |
|---|---|
| `finect_search` | Buscar productos por nombre o ISIN (siempre es el primer paso) |
| `finect_get_product` | Ficha resumen: gestora, categoría, precio, riesgo, comisión, valoraciones |
| `finect_get_profitability` | Rentabilidad por periodos, por años y, si se pide, por trimestres |
| `finect_get_price_history` | Precio día a día en un rango de fechas (obtenido de Yahoo Finance a partir del ISIN) |
| `finect_get_ratios` | Volatilidad, Sharpe, máxima caída, alpha, beta… a 1, 3, 5 y 10 años |
| `finect_get_portfolio` | Las 10 mayores posiciones y la distribución por activo, región y sector |
| `finect_get_documents` | Documentos oficiales (KID, folleto, informes). Puede bajar uno y extraer su texto |

Ejemplo de pregunta: *"Compara la rentabilidad y el riesgo de Azvalor Internacional con un ETF MSCI World"*.

## Instalación

Requisitos: Python 3.10+ y [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/ikermu01/finect-mcp.git
cd finect-mcp
uv sync
```

## Conectarlo a tu cliente

Sustituye `/ruta/a/finect-mcp` por la ruta donde lo clonaste. En Windows usa `/` en las rutas (p. ej. `C:/Users/tu-usuario/finect-mcp`).

### Claude Code

```bash
claude mcp add finect -s user -- uv --directory /ruta/a/finect-mcp run server.py
```

### Antigravity (`agy`)

```bash
agy mcp add finect -- uv --directory /ruta/a/finect-mcp run server.py
agy mcp list    # comprueba que aparece como "enabled"
```

Se guarda en `~/.gemini/config/mcp_config.json`. Para quitarlo: `agy mcp remove finect`.

### OpenCode

Añade esto a `opencode.json` en la raíz de tu proyecto, o a `~/.config/opencode/opencode.jsonc` para tenerlo en todos:

```json
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "finect": {
      "type": "local",
      "command": ["uv", "--directory", "/ruta/a/finect-mcp", "run", "server.py"],
      "enabled": true
    }
  }
}
```

Comprueba con `opencode mcp list` que sale como `connected`. Probado con OpenCode 1.15. En OpenCode V2 la documentación oficial coloca los servidores dentro de `mcp.servers`.

### Otros clientes (p. ej. Claude Desktop)

```json
{
  "mcpServers": {
    "finect": {
      "command": "uv",
      "args": ["--directory", "/ruta/a/finect-mcp", "run", "server.py"]
    }
  }
}
```

## Probarlo

```bash
uv run python test_mcp.py                                              # prueba rápida por terminal
npx @modelcontextprotocol/inspector uv --directory . run server.py      # interfaz web para probar tools
```

## Cómo funciona

1. **Catálogo**: lee el sitemap público de Finect (unos 50.000 productos) y lo guarda 24 h en `.cache/`.
2. **Ficha**: cada página pública incluye un JSON (`window.INITIAL_STATE`) con todos los datos del producto.
3. **Respuesta**: recorta ese JSON (unos 500 KB) a lo útil para que el modelo no gaste contexto.

Los detalles paso a paso están en [GUIA.md](GUIA.md).

## Límites

- Los precios son el último valor liquidativo publicado, no en tiempo real.
- La cartera puede tener meses de antigüedad (se indica en `holdings_date`).
- Si Finect cambia la estructura de su web, habrá que adaptar `fetch_model`.
- Pensado para uso personal y con caché. No lo uses para extracciones masivas y respeta los términos de uso de Finect.
