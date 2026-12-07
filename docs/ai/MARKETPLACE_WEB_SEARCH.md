# Marketplace web search (Trendyol / Namshi)

## Scope

Maral AI can query a web-search index for pages on the selected marketplace domain. It does **not** crawl retailer pages. Search results are links and search-index snippets only; they do not prove the current price, stock, size availability, or image-use rights.

The implementation uses Brave Web Search API. Its API key is stored on the Django server and is never sent to the browser.

## Why this is not a retailer scraper

Trendyol's current Terms of Use prohibit screen scraping, robots, web crawlers, spiders, data mining and other extraction tools without prior written consent. The repository therefore does not directly fetch Trendyol product or listing pages. Namshi's public seller / catalogue integration information also does not establish a general public catalogue-read API. Do not add a direct crawler, browser automation, proxy rotation, CAPTCHA solver, or access-control bypass.

If Maral later obtains written authorisation or a licensed catalogue feed, integrate that through the existing product-source provider pipeline and its authorisation gate.

## Setup

1. Create a Brave Search API key in the Brave Search API dashboard.
2. In `maral_backend/.env`, add:

   ```env
   BRAVE_SEARCH_API_KEY=your_server_side_key
   ```

3. Make sure `DJANGO_READ_DOT_ENV_FILE=true` is set in that same file.
4. Restart Django. No migration is required.
5. Sign in to the storefront, open Maral AI, and choose **Trendyol** or **Namshi** above the chat input before searching.

The assistant can also search **همه** (all sources) or the internal **مارال** catalogue.

## Result guarantees

- Results are restricted to the selected host (`trendyol.com` or `namshi.com`) and use HTTPS links.
- Only result URLs, titles, and brief search-index snippets are returned. The retailer product page is not fetched by this adapter.
- Product prices and stock are shown as unknown. Budget filters cannot be guaranteed from search snippets.
- Product photos are not copied or displayed by this adapter.
- Search-index results are informational links only. They are not saved as catalogue products and cannot be added to the Maral cart or used for order placement.
- A missing or invalid API key is reported as a provider configuration/authentication error; no synthetic products are substituted.

## Verification

Run the adapter tests:

```powershell
cd maral_backend
pytest tests/test_ai_web_search.py
```

The tests mock Brave's response and do not call either retailer.
