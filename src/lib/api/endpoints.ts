/**
 * Every backend call the storefront makes, typed and validated. Each call is declared through `ep()`, which also
 * records it in API_CALLS: src/test/api-contract.test.ts checks that manifest against docs/api/openapi.json, so an
 * endpoint or field that disappears from (or never existed in) the Django contract fails the test suite.
 */
import { z } from "zod";
import { request } from "./client";
import * as S from "./schemas";
import type {
  AddressInput,
  ApiAddress,
  ApiAIChat,
  ApiAIConversation,
  ApiCart,
  ApiCheckout,
  ApiFilters,
  ApiHomepage,
  ApiOrderCreated,
  ApiOrderDetail,
  ApiOrderSummary,
  ApiPayment,
  ApiProductCard,
  ApiProductDetail,
  ApiShippingMethods,
  ApiUser,
  CheckoutInput,
  Page,
  ProductQuery,
} from "./types";

type HttpMethod = "GET" | "POST" | "PUT" | "PATCH" | "DELETE";
export interface CallSpec {
  id: string;
  method: HttpMethod;
  template: string;
  body: string[];
  query: string[];
}
export const API_CALLS: CallSpec[] = [];

function ep(
  id: string,
  method: HttpMethod,
  template: string,
  spec: { body?: string[]; query?: string[] } = {},
) {
  API_CALLS.push({ id, method, template, body: spec.body ?? [], query: spec.query ?? [] });
  return (params: Record<string, string> = {}) =>
    template.replace(/\{(\w+)\}/g, (_, k: string) => encodeURIComponent(params[k] ?? ""));
}

const PRODUCT_QUERY = [
  "q",
  "category",
  "brand",
  "source",
  "size",
  "color",
  "price_min",
  "price_max",
  "sale",
  "available",
  "is_new",
  "sort",
  "page",
  "page_size",
];
const P = {
  homepage: ep("homepage", "GET", "/storefront/homepage"),
  categories: ep("categories", "GET", "/categories", { query: ["page_size"] }),
  products: ep("products", "GET", "/products", { query: PRODUCT_QUERY }),
  search: ep("search", "GET", "/products/search", { query: ["q", "page_size"] }),
  filters: ep("filters", "GET", "/products/filters", {
    query: PRODUCT_QUERY.filter((x) => !["page", "page_size", "sort"].includes(x)),
  }),
  product: ep("product", "GET", "/products/{slug}"),
  recent: ep("recent", "GET", "/products/recently-viewed", { query: ["ids"] }),

  csrf: ep("csrf", "GET", "/auth/csrf"),
  register: ep("register", "POST", "/auth/register", {
    body: ["email", "phone", "password", "first_name", "last_name", "language"],
  }),
  login: ep("login", "POST", "/auth/login", { body: ["identifier", "password"] }),
  logout: ep("logout", "POST", "/auth/logout"),
  me: ep("me", "GET", "/me"),
  meUpdate: ep("meUpdate", "PATCH", "/me", { body: ["first_name", "last_name", "language"] }),
  addresses: ep("addresses", "GET", "/me/addresses"),
  addressCreate: ep("addressCreate", "POST", "/me/addresses", {
    body: [
      "label",
      "recipient_name",
      "phone",
      "country",
      "province",
      "city",
      "address_line1",
      "address_line2",
      "postal_code",
      "delivery_instructions",
      "is_default",
    ],
  }),
  addressUpdate: ep("addressUpdate", "PATCH", "/me/addresses/{id}"),
  addressDelete: ep("addressDelete", "DELETE", "/me/addresses/{id}"),

  cart: ep("cart", "GET", "/cart"),
  cartCreate: ep("cartCreate", "POST", "/cart"),
  cartAdd: ep("cartAdd", "POST", "/cart/items", {
    body: ["product_id", "size", "color", "quantity"],
  }),
  cartUpdate: ep("cartUpdate", "PATCH", "/cart/items/{line_id}", { body: ["quantity"] }),
  cartRemove: ep("cartRemove", "DELETE", "/cart/items/{line_id}"),
  cartValidate: ep("cartValidate", "POST", "/cart/validate"),
  cartMerge: ep("cartMerge", "POST", "/cart/merge"),

  wishlist: ep("wishlist", "GET", "/wishlist", { query: ["page_size"] }),
  wishlistAdd: ep("wishlistAdd", "PUT", "/wishlist/items/{product_id}"),
  wishlistRemove: ep("wishlistRemove", "DELETE", "/wishlist/items/{product_id}"),

  shippingMethods: ep("shippingMethods", "GET", "/shipping/methods", {
    query: ["country", "city", "postal_code"],
  }),
  checkoutPreview: ep("checkoutPreview", "POST", "/checkout/preview", {
    body: ["address_id", "shipping_method", "currency"],
  }),
  checkoutCreate: ep("checkoutCreate", "POST", "/checkout", {
    body: ["address_id", "shipping_method", "currency"],
  }),
  orderCreate: ep("orderCreate", "POST", "/orders", {
    body: ["checkout_id", "accepted_total_irr", "initiate_payment"],
  }),
  checkoutPay: ep("checkoutPay", "POST", "/checkout/{checkout_id}/payment"),
  orders: ep("orders", "GET", "/orders", { query: ["page_size"] }),
  order: ep("order", "GET", "/orders/{ref}"),
  orderCancel: ep("orderCancel", "POST", "/orders/{ref}/cancel"),

  aiChat: ep("aiChat", "POST", "/ai/chat", {
    body: ["message", "language", "conversation_id", "product_references"],
  }),
  aiConversation: ep("aiConversation", "GET", "/ai/conversations/{public_id}"),
  aiConversationDelete: ep("aiConversationDelete", "DELETE", "/ai/conversations/{public_id}"),
  aiCompare: ep("aiCompare", "POST", "/ai/compare", { body: ["product_references"] }),
  aiRecommendations: ep("aiRecommendations", "POST", "/ai/recommendations", {
    body: ["query", "language"],
  }),
};

type Sig = { signal?: AbortSignal | undefined };
const ProductPage = S.pageOf(S.ProductCardSchema);
const ids = (v?: string[]) => (v && v.length ? v : undefined);

const productQuery = (q: ProductQuery) => ({
  q: q.q,
  category: ids(q.category),
  brand: ids(q.brand),
  source: ids(q.source),
  size: ids(q.size),
  color: ids(q.color),
  price_min: q.price_min,
  price_max: q.price_max,
  sale: q.sale ? true : undefined,
  available: q.available ? true : undefined,
  is_new: q.is_new ? true : undefined,
  sort: q.sort,
  page: q.page,
  page_size: q.page_size,
});

// ---- catalogue (public) ---------------------------------------------------------------------------------------
export const catalog = {
  homepage: (o: Sig = {}) => request<ApiHomepage>(P.homepage(), { schema: S.HomepageSchema, ...o }),
  categories: (o: Sig = {}) =>
    request<{ count: number; results: ApiHomepage["categories"] }>(P.categories(), {
      query: { page_size: 100 },
      schema: S.CategoryListSchema,
      ...o,
    }),
  products: (q: ProductQuery, o: Sig = {}) =>
    request<Page<ApiProductCard>>(P.products(), {
      query: productQuery(q),
      schema: ProductPage,
      ...o,
    }),
  search: (q: string, pageSize = 5, o: Sig = {}) =>
    request<Page<ApiProductCard>>(P.search(), {
      query: { q, page_size: pageSize },
      schema: ProductPage,
      ...o,
    }),
  filters: (q: ProductQuery, o: Sig = {}) => {
    const { page: _p, page_size: _s, sort: _o, ...rest } = productQuery(q);
    return request<ApiFilters>(P.filters(), { query: rest, schema: S.FiltersSchema, ...o });
  },
  product: (slug: string, o: Sig = {}) =>
    request<ApiProductDetail>(P.product({ slug }), { schema: S.ProductDetailSchema, ...o }),
  recentlyViewed: (idList: string[], o: Sig = {}) =>
    request<Page<ApiProductCard>>(P.recent(), {
      query: { ids: idList },
      schema: ProductPage,
      ...o,
    }),
};

// ---- account --------------------------------------------------------------------------------------------------
export const account = {
  /** Probe: 401 here simply means "signed out", so it must not trigger the session-lost handler. */
  me: (o: Sig = {}) => request<ApiUser>(P.me(), { schema: S.UserSchema, silentAuth: true, ...o }),
  login: (identifier: string, password: string) =>
    request<{ user: ApiUser; csrf_token: string }>(P.login(), {
      method: "POST",
      json: { identifier, password },
      schema: S.AuthResultSchema,
      silentAuth: true,
    }),
  register: (b: {
    email?: string;
    phone?: string;
    password: string;
    first_name: string;
    last_name: string;
    language?: string;
  }) =>
    request<{ user: ApiUser; csrf_token: string }>(P.register(), {
      method: "POST",
      json: b,
      schema: S.AuthResultSchema,
      silentAuth: true,
    }),
  logout: () => request<void>(P.logout(), { method: "POST", silentAuth: true }),
  update: (b: { first_name?: string; last_name?: string; language?: string }) =>
    request<ApiUser>(P.meUpdate(), { method: "PATCH", json: b, schema: S.UserSchema }),
  addresses: (o: Sig = {}) =>
    request<Page<ApiAddress>>(P.addresses(), { schema: S.pageOf(S.AddressSchema), ...o }),
  addAddress: (b: AddressInput) =>
    request<ApiAddress>(P.addressCreate(), { method: "POST", json: b, schema: S.AddressSchema }),
  updateAddress: (id: string, b: Partial<AddressInput>) =>
    request<ApiAddress>(P.addressUpdate({ id }), {
      method: "PATCH",
      json: b,
      schema: S.AddressSchema,
    }),
  deleteAddress: (id: string) => request<void>(P.addressDelete({ id }), { method: "DELETE" }),
};

// ---- cart / wishlist ------------------------------------------------------------------------------------------
export const cartApi = {
  get: (guestToken: string | null, o: Sig = {}) =>
    request<ApiCart>(P.cart(), { guestToken, schema: S.CartSchema, ...o }),
  create: () => request<ApiCart>(P.cartCreate(), { method: "POST", schema: S.CartSchema }),
  add: (
    guestToken: string | null,
    b: { product_id: string; size?: string | null; color?: string | null; quantity: number },
  ) =>
    request<ApiCart>(P.cartAdd(), {
      method: "POST",
      guestToken,
      json: { ...b, size: b.size ?? undefined, color: b.color ?? undefined },
      schema: S.CartSchema,
    }),
  update: (guestToken: string | null, lineId: string, quantity: number) =>
    request<ApiCart>(P.cartUpdate({ line_id: lineId }), {
      method: "PATCH",
      guestToken,
      json: { quantity },
      schema: S.CartSchema,
    }),
  remove: (guestToken: string | null, lineId: string) =>
    request<ApiCart>(P.cartRemove({ line_id: lineId }), {
      method: "DELETE",
      guestToken,
      schema: S.CartSchema,
    }),
  validate: (guestToken: string | null) =>
    request<z.infer<typeof S.CartValidationSchema>>(P.cartValidate(), {
      method: "POST",
      guestToken,
      schema: S.CartValidationSchema,
    }),
  /** After login: folds the guest cart (identified by X-Guest-Token) into the customer's cart. */
  merge: (guestToken: string) =>
    request<ApiCart>(P.cartMerge(), { method: "POST", guestToken, schema: S.CartSchema }),
};
export const wishlistApi = {
  list: (o: Sig = {}) =>
    request<Page<ApiProductCard>>(P.wishlist(), {
      query: { page_size: 100 },
      schema: ProductPage,
      ...o,
    }),
  add: (productId: string) =>
    request<{ product_id: string; in_wishlist: boolean }>(
      P.wishlistAdd({ product_id: productId }),
      { method: "PUT", schema: S.WishlistPutSchema },
    ),
  remove: (productId: string) =>
    request<unknown>(P.wishlistRemove({ product_id: productId }), { method: "DELETE" }),
};

// ---- checkout / orders ----------------------------------------------------------------------------------------
export const checkoutApi = {
  shippingMethods: (a: { country: string; city?: string; postal_code?: string }, o: Sig = {}) =>
    request<ApiShippingMethods>(P.shippingMethods(), {
      query: a,
      schema: S.ShippingMethodsSchema,
      ...o,
    }),
  preview: (b: CheckoutInput, o: Sig = {}) =>
    request<ApiCheckout>(P.checkoutPreview(), {
      method: "POST",
      json: b,
      schema: S.CheckoutSchema,
      ...o,
    }),
  create: (b: CheckoutInput) =>
    request<ApiCheckout>(P.checkoutCreate(), { method: "POST", json: b, schema: S.CheckoutSchema }),
  /** One idempotency key per user intent: a double click or a retry cannot create two orders. */
  placeOrder: (
    b: { checkout_id: string; accepted_total_irr?: string; initiate_payment?: boolean },
    idempotencyKey: string,
  ) =>
    request<ApiOrderCreated>(P.orderCreate(), {
      method: "POST",
      json: b,
      idempotencyKey,
      schema: S.OrderCreatedSchema,
    }),
  pay: (checkoutId: string, idempotencyKey: string) =>
    request<ApiPayment>(P.checkoutPay({ checkout_id: checkoutId }), {
      method: "POST",
      json: {},
      idempotencyKey,
      schema: S.PaymentSchema,
    }),
};
export const ordersApi = {
  list: (o: Sig = {}) =>
    request<Page<ApiOrderSummary>>(P.orders(), {
      query: { page_size: 50 },
      schema: S.pageOf(S.OrderSummarySchema),
      ...o,
    }),
  get: (ref: string, o: Sig = {}) =>
    request<ApiOrderDetail>(P.order({ ref }), { schema: S.OrderDetailSchema, ...o }),
  cancel: (ref: string) => request<unknown>(P.orderCancel({ ref }), { method: "POST", json: {} }),
};

// ---- assistant ------------------------------------------------------------------------------------------------
export const aiApi = {
  chat: (
    b: {
      message: string;
      conversation_id?: string | undefined;
      language?: string | undefined;
      product_references?: { source: string; id: string }[] | undefined;
      preferred_sources?: ("maral" | "trendyol" | "namshi")[] | undefined;
    },
    o: Sig = {},
  ) =>
    request<ApiAIChat>(P.aiChat(), {
      method: "POST",
      json: b,
      schema: S.AIChatSchema,
      timeoutMs: 45_000,
      retry: false,
      ...o,
    }),
  conversation: (id: string, o: Sig = {}) =>
    request<ApiAIConversation>(P.aiConversation({ public_id: id }), {
      schema: S.AIConversationSchema,
      ...o,
    }),
  deleteConversation: (id: string) =>
    request<void>(P.aiConversationDelete({ public_id: id }), { method: "DELETE" }),
  compare: (refs: { source: string; id: string }[], o: Sig = {}) =>
    request<z.infer<typeof S.AICompareSchema>>(P.aiCompare(), {
      method: "POST",
      json: { product_references: refs },
      schema: S.AICompareSchema,
      timeoutMs: 45_000,
      ...o,
    }),
  recommend: (query: string, o: Sig = {}) =>
    request<{ products: z.infer<typeof S.AIProductSchema>[] }>(P.aiRecommendations(), {
      method: "POST",
      json: { query },
      ...o,
    }),
};
