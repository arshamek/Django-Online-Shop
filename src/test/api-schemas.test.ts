import { describe, expect, it } from "vitest";
import * as S from "@/lib/api/schemas";
import {
  toProduct,
  toProductDetail,
  finalPrice,
  toman,
  faDigits,
  formatDate,
  deliveryText,
  setFormatLang,
} from "@/lib/shop-data";
import { mapCart } from "@/lib/shop-store";
import { mapReply } from "@/lib/data/assistant";
import homepage from "./fixtures/homepage.json";
import list from "./fixtures/product-list.json";
import detail from "./fixtures/product-detail.json";
import filters from "./fixtures/filters.json";
import cart from "./fixtures/cart.json";
import auth from "./fixtures/auth-result.json";
import address from "./fixtures/address.json";
import methods from "./fixtures/shipping-methods.json";
import preview from "./fixtures/checkout-preview.json";
import checkout from "./fixtures/checkout.json";
import created from "./fixtures/order-created.json";
import order from "./fixtures/order-detail.json";
import orders from "./fixtures/orders-list.json";
import chat from "./fixtures/ai-chat.json";
import compare from "./fixtures/ai-compare.json";
import conversation from "./fixtures/ai-conversation.json";

// These fixtures are real responses captured from the Django backend (see docs/frontend-integration).
describe("response schemas accept real backend payloads", () => {
  const cases: [string, { parse: (v: unknown) => unknown }, unknown][] = [
    ["homepage", S.HomepageSchema, homepage],
    ["product list", S.pageOf(S.ProductCardSchema), list],
    ["product detail", S.ProductDetailSchema, detail],
    ["filters", S.FiltersSchema, filters],
    ["cart", S.CartSchema, cart],
    ["auth result", S.AuthResultSchema, auth],
    ["address", S.AddressSchema, address],
    ["shipping methods", S.ShippingMethodsSchema, methods],
    ["checkout preview", S.CheckoutSchema, preview],
    ["checkout", S.CheckoutSchema, checkout],
    ["order created", S.OrderCreatedSchema, created],
    ["order detail", S.OrderDetailSchema, order],
    ["orders list", S.pageOf(S.OrderSummarySchema), orders],
    ["ai chat", S.AIChatSchema, chat],
    ["ai compare", S.AIChatSchema, compare],
    ["ai conversation", S.AIConversationSchema, conversation],
  ];
  it.each(cases)("%s", (_n, schema, fx) => {
    expect(() => schema.parse(fx)).not.toThrow();
  });
  it("rejects a product without its price (never silently drops required data)", () => {
    const bad = {
      ...(list as { results: Record<string, unknown>[] }).results[0],
      price: undefined,
    };
    expect(S.ProductCardSchema.safeParse(bad).success).toBe(false);
  });
});

describe("API → view-model adapters", () => {
  const card = S.ProductCardSchema.parse((list as { results: unknown[] }).results[0]);
  it("keeps server prices and identifiers, converts nothing client-side", () => {
    const p = toProduct(card);
    expect(p.id).toBe(card.id);
    expect(p.slug).toBe(card.slug);
    expect(p.finalToman).toBe(Number(card.price.final.amount));
    expect(finalPrice(p)).toBe(Number(card.price.final.amount));
    expect(p.priceToman).toBe(Number(card.price.list.amount));
    expect(p.originalCurrency).toBe(card.price.original?.currency);
    expect(p.sizes.length).toBe(card.sizes.length);
    expect(p.sizes[0]).toHaveProperty("code");
    expect(p.fulfillmentType).toBe(card.fulfillment_type);
  });
  it("keeps every variant of the detail response", () => {
    const d = toProductDetail(S.ProductDetailSchema.parse(detail));
    expect(d.variants.length).toBe((detail as { variants: unknown[] }).variants.length);
    expect(d.variants.every((v) => v.finalToman > 0)).toBe(true);
    expect(d.related.length).toBeGreaterThan(0);
  });
  it("maps the cart with server totals", () => {
    const m = mapCart(S.CartSchema.parse(cart));
    expect(m.lines[0]!.lineId).toBe((cart as { items: { line_id: string }[] }).items[0]!.line_id);
    expect(m.totals.total).toBe(
      Number((cart as { totals: { total: { amount: string } } }).totals.total.amount),
    );
    expect(m.totals.count).toBe((cart as { item_count: number }).item_count);
  });
  it("maps assistant replies including comparison rows and non-purchasable source items", () => {
    const r = mapReply(S.AIChatSchema.parse(compare));
    expect(r.comparison?.rows.length).toBeGreaterThan(0);
    expect(r.comparison?.rows.some((x) => x.attribute === "source")).toBe(false);
    const c = mapReply(S.AIChatSchema.parse(chat));
    expect(c.items.every((i) => i.slug === null || typeof i.slug === "string")).toBe(true);
  });
});

describe("locale-aware formatting", () => {
  it("formats prices and digits per language", () => {
    setFormatLang("fa");
    expect(toman(18_400_000)).toBe("۱۸٬۴۰۰٬۰۰۰ تومان");
    expect(faDigits("12")).toBe("۱۲");
    setFormatLang("en");
    expect(toman(18_400_000)).toBe("18,400,000 Toman");
    expect(faDigits("12")).toBe("12");
    setFormatLang("ar");
    expect(toman(1500)).toContain("تومان");
    expect(faDigits("12")).toBe("١٢");
    setFormatLang("tr");
    expect(toman(18_400_000)).toBe("18.400.000 Toman");
    setFormatLang("fa");
  });
  it("formats dates in the Persian calendar for fa and Gregorian otherwise", () => {
    expect(formatDate("2026-12-05T10:00:00Z", "fa")).toMatch(/۱۴۰۵/);
    expect(formatDate("2026-12-05T10:00:00Z", "en")).toMatch(/2026/);
    expect(formatDate("nope", "fa")).toBe("");
  });
  it("renders delivery estimates", () => {
    expect(deliveryText({ min: 2, max: 4, unit: "working_days" }, "en")).toBe("2 تا 4 روز کاری");
    expect(deliveryText(null)).toBeNull();
  });
});
