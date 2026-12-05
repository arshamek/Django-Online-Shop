# Phase 11: frontend ↔ backend integration report

The React storefront now reads and writes real Django data. The visual design was not touched: same layouts, routes,
glassmorphism, animations, Persian RTL, typography and product cards. This report says what was connected, what was verified
and how, what the backend contract turned out to look like, and what is still static or missing.

## 1. Summary

| Area | Result |
|---|---|
| Home, listing, filters, search, product detail | Live from `/storefront/homepage`, `/products`, `/products/filters`, `/products/search`, `/products/{slug}` |
| Cart (guest + account), wishlist | Live. Guest cart by one-time token, merged into the account cart on sign-in. Wishlist is account-only (the API has no guest wishlist) |
| Register, sign in, profile, addresses, order history | Live, HttpOnly cookie session + CSRF, keep-alive refresh |
| Checkout (address → shipping → quote → order) | Live, idempotent order creation |
| **Payment initiation** | **Wired, but not verified**: no payment provider is configured in the backend, see §6 |
| AI assistant | Live for signed-in customers. The backend runs it in its deterministic **demo mode** (no AI provider configured) and the UI says so |
| Mock data | Moved to `src/lib/demo/`, reachable only in `npm run dev` with `VITE_DEMO_MODE=true` and no `VITE_API_URL`. Verified absent from the production bundle |
| Not done | UI-label translation (§7), a CMS for hero/banners (no endpoint), newsletter (no endpoint), see §7 |

## 2. How it is built

* **API client** `src/lib/api/client.ts`: origin from `VITE_API_URL` (public value only; no secrets anywhere in `VITE_*`),
  15 s timeout (`VITE_API_TIMEOUT_MS`), caller cancellation (TanStack Query's `AbortSignal`) told apart from timeout, one retry
  for GET on network/timeout/502+, never for POST. CSRF token fetched once, rotated from login/register/refresh bodies, one
  automatic retry on `csrf_failed`. `X-Guest-Token`, `Idempotency-Key` and `Accept-Language` headers. Every error becomes one
  `ApiError` with `kind` (`network`, `timeout`, `aborted`, `unauthorized`, `forbidden`, `csrf`, `not_found`, `validation`,
  `conflict`, `rate_limited`, `server`, `invalid_response`, `unconfigured`), the server `code`, normalized `fields` and
  `request_id`. A 401 on an authenticated call signs the UI out once with a toast; a failed login does not.
* **Auth**: the backend uses cookie sessions, not JWT, so there is no token to store or refresh in JavaScript. The session is
  kept alive with `POST /auth/refresh` on start and every 12 h.
* **Response validation** `schemas.ts` (zod, `.passthrough()`): unknown extra fields are kept, a missing required field
  fails loudly as `invalid_response` instead of rendering a half-empty product. **Types** `types.ts` are inferred from those
  schemas (Product, ProductVariant, Price, Brand, Category, Cart, CartItem, Customer, Address, Order, Payment, AI message…), so
  they cannot drift from the runtime check.
* **Data layer** `src/lib/data/*` returns view models; components never call the client or demo data directly. The live and
  demo implementations share one interface.
* **View model** `src/lib/shop-data.ts`: `Product` keeps every field the API returns that matters for buying (variants,
  fulfillment type, availability status, price range, source, machine-translation flag…). **Prices are never computed in the
  browser** (`finalPrice(p)` returns the server's `price.final`).
* **State**: `useShop()` keeps its shape (cart, wishlist, language, drawers); the cart is now server state. Cart lines are
  addressed by server `line_id`.

## 3. Screen by screen

| Screen | Wiring | States covered |
|---|---|---|
| Home | Categories, trending (= discounted, per API), new arrivals, brands, source tiles | skeleton, empty, error + retry |
| Listing | Server-side filters (category, brand, source, size, colour, max price, sale, availability), sort, "show more" pagination (12/page), facets, debounced price slider | skeleton, dimmed refresh, empty + reset, error + retry, next-page error |
| Search overlay | Debounced `/products/search`, auto-cancelled | skeleton rows, no results, error + retry |
| Product | Images, colour/size availability **per variant combination**, variant price, source, fulfillment, delivery estimate from the API, specifications, real reviews, related, recently viewed | skeleton, 404, error + retry |
| Cart drawer | Add / update / remove, re-priced and re-validated every time it opens, per-line busy state, server issues and warnings | loading, empty, error + retry |
| Wishlist | Optimistic add/remove with rollback | signed-out prompt, skeleton, empty, error |
| Account | Sign in / register (rendered inside `/account`; no new routes), profile edit, orders with expandable detail and "pay", addresses add/delete | skeleton, error, server field errors |
| Checkout | Account → saved/new address → server shipping methods → **server quote** → order → redirect to the gateway if the API returns one | each step has loading/error; stale-price and out-of-stock errors send the customer back to the summary |
| AI chat | `/ai/chat`, conversation restored from `/ai/conversations/{id}`, product cards, comparison table, "compare these" button | sign-in required, typing, error + retry |

Text changes that were necessary for accuracy (the only copy edits): cart "final amount" → **"estimated amount"** plus a note that
the final price is confirmed at checkout; footer "all prices are samples" now appears only in demo mode.

## 4. Verification (what was actually run)

| Check | Result |
|---|---|
| `tsc --noEmit` | clean |
| `npm test` | **80 tests pass**: client (headers, CSRF, timeouts, cancellation, retries, error normalization), schemas against 16 **real backend responses** saved as fixtures, adapters, locale formatting, and the **OpenAPI contract test** |
| OpenAPI contract test | every one of the 40 calls the storefront makes (`API_CALLS`) exists in `docs/api/openapi.json` with the same method, and every body field / query param is declared |
| `npm run test:live` | **11 end-to-end tests pass against a running Django backend** with the real client: listing/sort/filters/pagination, search, detail, guest cart, register + cart merge, wishlist, address, shipping, quote, order, **double submit with the same idempotency key creates one order**, order history, AI chat + comparison, logout (401), wrong-password vs login |
| Production build | succeeds; scanned the output: no demo catalogue, demo store or demo banner |
| Real browser (Chromium) against the live backend | home, listing, product, cart drawer, sign-in panel, **register → guest cart merged → address → shipping → quote → order placed → order listed**, plus 390 px mobile home and listing. No console or network errors apart from the sandbox having no internet for Google Fonts and the expected 401 of the signed-out `/me` probe. `dir="rtl"`, `lang="fa"`; no horizontal overflow on mobile |
| ESLint | 0 errors other than Prettier formatting in original files I left byte-identical (`Footer.tsx`, `Header.tsx` have long lines the project's Prettier config rejects; the original repository has the same errors); 16 `react-refresh` warnings |

The browser run found two real bugs that unit tests had not (a wrong response envelope for `/categories`, and a price preview
firing against an emptied cart after ordering). Both are fixed and the first is covered by the live test.

**Not verified, so do not assume it works:** real payment redirect and return (no provider), a real AI provider, the Arabic and
Turkish rendering (only formatting is tested), the filter sidebar and wishlist heart clicked by hand in a browser (their API
calls are covered by the live test, the click paths were not driven), the AI widget and mobile checkout in a browser, and
anything on a non-SQLite database. The backend used for all of this was a throwaway SQLite instance; its pricing rules were the
backend's own **synthetic test fixtures**, so absolute prices seen in tests mean nothing.

## 5. Contract findings (frontend call vs OpenAPI vs real responses)

No required product field was dropped or defaulted to make a mismatch go away.

| # | Finding | Impact | Handling |
|---|---|---|---|
| 1 | OpenAPI omits `page` / `page_size` for `/products`, `/products/search`, `/orders` (custom paginator) | schema/codegen users would not know pagination exists | works at runtime; allow-listed in the contract test with a comment so the gap stays visible. **Backend fix suggested**: declare the paginator parameters |
| 2 | `/categories` returns `{count, results}` only; other lists also have `page`, `next`, `previous` | inconsistent envelope | separate schema (`CategoryListSchema`) |
| 3 | Checkout line `name` is in the catalogue language, not the request language (cart and product are localized) | an English product name inside a Persian checkout | UI shows the cart's localized name for the same variant; **backend fix suggested** |
| 4 | Cart totals are `price_basis: storefront_estimate`; the checkout quote is authoritative and can differ (in my environment by a lot, because the test pricing rules differ from the demo list prices) | customer sees two numbers | cart labelled "estimated", checkout shows the server quote and any warnings, and sends `accepted_total_irr` with the order |
| 5 | `PATCH /me` takes `language` at the top level; a nested `profile.language` is silently ignored (HTTP 200, no change) | easy to think the preference was saved | client sends the top-level field |
| 6 | `GET /products/filters` has no `page`/`sort` etc.; `ids` is not a `/products` filter (recently-viewed has its own endpoint) | none | manifest corrected after the contract test caught it |
| 7 | Checkout / order item images may be API-relative paths | broken thumbnails if used as-is | resolved against the API origin |

## 6. Backend configuration the storefront depends on

1. **Pricing must be configured**, otherwise `POST /checkout` answers `422 price_unavailable` for every item. `seed_pricing_defaults`
   leaves everything `pending`: an exchange rate that is fresh (it expired within minutes in my sandbox), a published rule set and
   source prices are required. The storefront shows the server's message; it cannot work around this and should not.
2. **Payments**: with no provider configured, `POST /orders` still creates the order (`PENDING_PAYMENT`) and returns
   `payment_error`. The UI says the order is saved and awaiting payment, and the account's order list offers "pay" again.
3. **AI**: needs a signed-in user (401 otherwise). Without a configured provider the backend answers in `demo_mode`; the chat
   header then shows "(حالت نمایشی)".
4. **CORS / cookies**: set `CORS_ALLOWED_ORIGINS` and `CSRF_TRUSTED_ORIGINS` to the storefront origin; storefront and API must be
   same-site or `COOKIE_SAMESITE=None` over HTTPS (see `docs/api/ACCOUNTS_API.md`).

## 7. What is still static, absent or different

* **Hero, banners, promo copy and category tile art** are static: the API has no CMS endpoint. The top banner
  "free shipping over 20 million Toman" is the original static text and is **not backed by any backend rule**; change or remove
  it once shipping rules are final.
* **Newsletter form** has no endpoint: it still only shows the original "(نسخه نمایشی)" confirmation and stores nothing.
* **Size guide table** is generic static content (the API has no size charts).
* **Languages**: product text comes from the backend in the selected language (`Accept-Language`), and numbers, prices and dates
  are formatted per locale (Persian digits and Jalali dates for `fa`, Arabic-Indic digits for `ar`, Latin for `en`/`tr`).
  The **interface labels are still Persian** (there was no i18n layer; translating them is its own task) and the shell stays RTL on
  purpose, with `dir="auto"` on backend-supplied text so English/Turkish names align correctly.
* **Product page `<title>`** is set in the browser once data arrives; the server-rendered HTML has a generic title (SEO impact).
* **Missing in the original UI, so not added**: order cancel, address edit / default, review submission, a dedicated compare page
  (comparison happens through the AI chat), guest checkout and guest wishlist (not offered by the API).
* Currency is always requested as Toman (`IRT`); no currency switcher exists.
* `package-lock.json` was already out of sync with `package.json` (and `npm ci` fails); install with
  `npm install --legacy-peer-deps` as the README says. The lockfile was left untouched.

## 8. Acceptance criteria

| Criterion | Status | Evidence |
|---|---|---|
| Homepage uses real backend data | ✅ | browser + live test |
| Product listing works | ✅ | browser + live test (pagination, sort) |
| Search works | ✅ API / ◐ UI | live test; overlay code path not driven in a browser |
| Filters work | ✅ API / ◐ UI | live test (category, sale, price); sidebar clicks not driven |
| Product details work | ✅ | browser + live test |
| Cart works | ✅ | browser (add, drawer, merge) + live test (update, remove) |
| Wishlist works | ✅ API / ◐ UI | live test; heart click not driven |
| Authentication works | ✅ | browser register, live test register/login/logout/401 |
| Checkout works | ✅ up to the order / ⛔ payment | browser + live test; payment provider absent |
| Order history works | ✅ | browser + live test |
| AI chat works (configured or explicit demo) | ✅ API / ◐ UI | live test; backend in demo mode, labelled |
| Mobile layout remains correct | ◐ | 390 px home and listing checked, no overflow; product/checkout not checked on mobile |
| RTL remains correct | ✅ | `dir=rtl`, screenshots; Arabic/Turkish rendering not visually checked |
| Existing UI styling preserved | ✅ | untouched design tokens/CSS; screenshots; the only visual additions are skeletons, error/empty states, sign-in panel, disabled-option styling |

## 9. Files

Changed (18): `README.md`, `package.json` (two scripts), `vitest.config.ts`, `src/router.tsx` (query defaults), `src/routes/{__root,index,shop,product.$id,checkout,account,wishlist}.tsx`,
`src/components/shop/{Header,ProductCard,CartDrawer,AIChat}.tsx`, `src/lib/{shop-data,shop-store}.ts(x)`, and `Footer.tsx` (one line).
New: `src/lib/api/*` (client, env, errors, schemas, types, endpoints), `src/lib/{auth,hooks,guest}`, `src/lib/data/*`,
`src/lib/demo/*` (dev-only), `src/components/shop/{AuthPanel,States}.tsx`, `src/test/*` (+ 16 fixtures), `vitest.live.config.ts`,
`docs/api/openapi.json`, `.env.example`. Removed: `src/test/shop-rules.test.ts` (moved to `demo-rules.test.ts`).
The backend was not modified.

Regenerate the contract with `npm run api:schema`; run `npm test` to see any drift.
