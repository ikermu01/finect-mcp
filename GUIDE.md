# Guide: how `finect-mcp` was built

This document explains **why** the server is built the way it is, for anyone who wants to understand it or adapt it to another website.
To install and use it, see the [README](README.md).

An MCP (Model Context Protocol) server is a **small program that the client (Claude, OpenCode…) launches and sends questions to**.
You define *tools* (functions with a name, a description and parameters) and the model decides when to call them.

## Step 0 · Research the source (the most important step)
Before writing any code, find out *how Finect delivers its data*. In order of preference:

| Option | Status on Finect |
|---|---|
| Documented official API | None |
| JSON embedded in the page | **Yes: `window.INITIAL_STATE`** ← this is what we use |
| Scraping HTML with CSS selectors | Fragile: class names like `partials__Value-sc-1jat1tl-7` change on their own |
| Guessing internal endpoints | Ruled out: undocumented, and we don't know whether they're allowed |

We also read `robots.txt`: it allows `/fondos-inversion`, `/etfs`, `/planes-pensiones` and the sitemap,
but **disallows `/acciones/`** (stocks). That's why this MCP doesn't cover stocks (use `yahoo-finance-mcp` for that).

## Step 1 · Product index (`load_index`)
A product page is requested by URL: `/fondos-inversion/ES0112611001-Azvalor_internacional_fi`.
So that users can say "azvalor" instead of the ISIN, we use the **official sitemap**
(`/v4/bff/sitemap/funds.xml`, `etfs.xml`, `plans.xml`, about 50,000 URLs). A regex extracts the ISIN and the name
from each URL, and the result is cached for 24 h in `.cache/index.json`. Search is 100% local.

## Step 2 · Read a product page (`fetch_model`)
The page contains `window.INITIAL_STATE=` holding a **JSON string that contains another JSON**
(double encoding). It is extracted with `raw_decode` and then passed through `json.loads` again.
The data lives in `state["fund"]["fund"]["model"]`, and the structure is the same for funds, ETFs and plans.
Pages are cached in memory for 10 minutes to avoid repeated requests.

## Step 3 · Design the tools
- A tool is a Python function decorated with `@mcp.tool()`. **What the model "sees" is the docstring and the
  types**, so the docstring explains *when to use it, what it returns and in which units*.
- The original JSON weighs about 490 KB. Returning it whole would waste the model's context, so
  **it is trimmed and renamed** down to the useful parts.
- Errors are returned as `{"error": ...}` text instead of raising exceptions: the model
  reads them and fixes its call.
- Finect doesn't publish daily price history, so `finect_get_price_history` gets it from
  Yahoo Finance by searching for the ISIN, and checks it against Finect's latest price.
- `finect_get_documents` only downloads a PDF when the user explicitly asks for it, and sanitizes the
  file name because it comes from an external website.

## Step 4 · If Finect changes its website
Everything depends on a single point: `fetch_model`. If `INITIAL_STATE` disappears, it reports
"page has no INITIAL_STATE" and only that function needs to be adapted.
