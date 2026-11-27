# finect-mcp

An **MCP** (Model Context Protocol) server that lets Claude or any other MCP client query public data from **[Finect](https://www.finect.com)**: mutual funds, ETFs and pension plans (mainly the Spanish market).

> Educational, unofficial project. Not affiliated with Finect. It provides information, not financial advice.

## What it can do

| Tool | What it's for |
|---|---|
| `finect_search` | Find products by name or ISIN (always the first step) |
| `finect_get_product` | Summary: management company, category, price, risk, fees, ratings |
| `finect_get_profitability` | Returns by period, by calendar year and, optionally, by quarter |
| `finect_get_price_history` | Daily prices over a date range (fetched from Yahoo Finance using the ISIN) |
| `finect_get_ratios` | Volatility, Sharpe, max drawdown, alpha, beta… over 1, 3, 5 and 10 years |
| `finect_get_portfolio` | Top 10 holdings and breakdown by asset class, region and sector |
| `finect_get_documents` | Official documents (KID, prospectus, reports). Can download one and extract its text |

Example prompt: *"Compare the returns and risk of Azvalor Internacional with an MSCI World ETF"*.

## Installation

Requirements: Python 3.10+ and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/ikermu01/finect-mcp.git
cd finect-mcp
uv sync
```

## Connect it to your client

Replace `/path/to/finect-mcp` with the folder where you cloned it. On Windows, use `/` in paths (e.g. `C:/Users/your-user/finect-mcp`).

### Claude Code

```bash
claude mcp add finect -s user -- uv --directory /path/to/finect-mcp run server.py
```

### Antigravity (`agy`)

```bash
agy mcp add finect -- uv --directory /path/to/finect-mcp run server.py
agy mcp list    # check that it shows as "enabled"
```

It is saved to `~/.gemini/config/mcp_config.json`. To remove it: `agy mcp remove finect`.

### OpenCode

Add this to `opencode.json` in your project root, or to `~/.config/opencode/opencode.jsonc` to make it available in every project:

```json
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "finect": {
      "type": "local",
      "command": ["uv", "--directory", "/path/to/finect-mcp", "run", "server.py"],
      "enabled": true
    }
  }
}
```

Run `opencode mcp list` and check that it shows as `connected`. Tested with OpenCode 1.15. For OpenCode V2, the official docs place servers inside `mcp.servers`.

### Other clients (e.g. Claude Desktop)

```json
{
  "mcpServers": {
    "finect": {
      "command": "uv",
      "args": ["--directory", "/path/to/finect-mcp", "run", "server.py"]
    }
  }
}
```

## Testing

```bash
uv run python test_mcp.py                                              # quick test from the terminal
npx @modelcontextprotocol/inspector uv --directory . run server.py      # web UI to try the tools
```

## How it works

1. **Catalog**: reads Finect's public sitemap (about 50,000 products) and caches it for 24 h in `.cache/`.
2. **Product page**: every public page embeds a JSON object (`window.INITIAL_STATE`) with all the product data.
3. **Response**: trims that JSON (about 500 KB) down to the useful parts so the model doesn't waste context.

The step-by-step details are in [GUIDE.md](GUIDE.md).

## Limitations

- Prices are the latest published NAV, not real time.
- Portfolio holdings may be months old (shown in `holdings_date`).
- If Finect changes its site structure, `fetch_model` will need to be adapted.
- Intended for personal use, with caching. Don't use it for bulk scraping, and respect Finect's terms of use.
