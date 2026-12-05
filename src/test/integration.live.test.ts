import { beforeAll, describe, expect, it } from "vitest";
import { __setFetch, request } from "@/lib/api/client";
import { ApiError } from "@/lib/api/errors";
import {
  account,
  aiApi,
  cartApi,
  catalog,
  checkoutApi,
  ordersApi,
  wishlistApi,
} from "@/lib/api/endpoints";
import { toProduct, toProductDetail } from "@/lib/shop-data";
import { mapCart } from "@/lib/shop-store";

/** Minimal cookie jar so the real client (which relies on HttpOnly session + CSRF cookies) works in Node. */
const jar = new Map<string, string>();
const jarFetch: typeof fetch = async (input, init) => {
  const headers = new Headers(init?.headers);
  if (jar.size) headers.set("Cookie", [...jar].map(([k, v]) => `${k}=${v}`).join("; "));
  const res = await fetch(input, { ...init, headers });
  for (const c of res.headers.getSetCookie()) {
    const [kv] = c.split(";");
    const i = kv!.indexOf("=");
    const k = kv!.slice(0, i),
      v = kv!.slice(i + 1);
    if (/max-age=0|expires=thu, 01 jan 1970/i.test(c)) jar.delete(k);
    else jar.set(k, v);
  }
  return res;
};
const email = `live-${Date.now()}@example.com`;
const password = "Str0ng-Passw0rd!x";
const key = () => crypto.randomUUID();

describe.skipIf(!process.env["MARAL_LIVE_API"])("storefront ↔ Django integration", () => {
  beforeAll(() => {
    __setFetch(jarFetch);
  });

  it("homepage serves real categories, trending and new arrivals", async () => {
    const h = await catalog.homepage();
    expect(h.categories.length).toBeGreaterThan(0);
    expect(h.trending.length + h.new_arrivals.length).toBeGreaterThan(0);
    expect((await catalog.categories()).results.length).toBeGreaterThan(0);
  });

  let slug = "",
    productId = "",
    firstPage: string[] = [];
  it("product listing: pagination, sorting, filters, facets", async () => {
    const p1 = await catalog.products({ page: 1, page_size: 4 });
    expect(p1.results.length).toBe(4);
    expect(p1.next).not.toBeNull();
    const p2 = await catalog.products({ page: 2, page_size: 4 });
    firstPage = p1.results.map((x) => x.id);
    expect(p2.results.some((x) => firstPage.includes(x.id))).toBe(false);
    const asc = (await catalog.products({ sort: "price_asc", page_size: 12 })).results.map((x) =>
      Number(x.price.final.amount),
    );
    expect(asc).toEqual([...asc].sort((a, b) => a - b));
    const f = await catalog.filters({});
    expect(f.categories.length).toBeGreaterThan(0);
    const cat = f.categories[0]!.slug;
    const inCat = await catalog.products({ category: [cat], page_size: 24 });
    expect(inCat.results.every((x) => x.category.slug === cat)).toBe(true);
    const sale = await catalog.products({ sale: true, page_size: 24 });
    expect(sale.results.every((x) => x.price.discount_percent > 0)).toBe(true);
    const capped = await catalog.products({ price_max: 6_000_000, page_size: 24 });
    expect(capped.results.every((x) => Number(x.price.final.amount) <= 6_000_000)).toBe(true);
    const priced = p1.results.find((x) => x.available)!;
    slug = priced.slug;
    productId = priced.id;
  });

  it("search returns relevant products", async () => {
    const r = await catalog.search("کیف");
    expect(r.count).toBeGreaterThan(0);
  });

  it("product detail: images, variants, sizes, colours, prices, source, availability", async () => {
    const d = toProductDetail(await catalog.product(slug));
    expect(d.images.length).toBeGreaterThan(0);
    expect(d.variants.length).toBeGreaterThan(0);
    expect(d.finalToman).toBeGreaterThan(0);
    expect(d.sourceName).toBeTruthy();
    expect(typeof d.available).toBe("boolean");
    const unknown = await request(`/products/does-not-exist-${Date.now()}`).catch(
      (e: unknown) => e,
    );
    expect((unknown as ApiError).kind).toBe("not_found");
  });

  let guest = "";
  it("guest cart: create, add, update, remove", async () => {
    const created = await cartApi.create();
    guest = created.guest_token!;
    expect(guest).toBeTruthy();
    const d = await catalog.product(slug);
    const v = d.variants.find((x) => x.available)!;
    let c = await cartApi.add(guest, {
      product_id: productId,
      size: v.size?.code ?? null,
      color: v.color?.code ?? null,
      quantity: 1,
    });
    expect(c.item_count).toBe(1);
    c = await cartApi.update(guest, c.items[0]!.line_id, 3);
    expect(c.item_count).toBe(3);
    expect(mapCart(c).totals.total).toBeGreaterThan(0);
    const again = await cartApi.get(guest);
    expect(again.item_count).toBe(3);
  });

  it("registration, session, profile and guest-cart merge on login", async () => {
    const reg = await account.register({ email, password, first_name: "سارا", last_name: "تست" });
    expect(reg.user.email).toBe(email);
    const merged = await cartApi.merge(guest);
    expect(merged.item_count).toBe(3);
    expect((await account.me()).email).toBe(email);
    expect((await account.update({ first_name: "ساره" })).first_name).toBe("ساره");
    const weak = (await account
      .register({ email: `w${email}`, password: "123", first_name: "a", last_name: "b" })
      .catch((e: unknown) => e)) as ApiError;
    expect(weak.kind).toBe("validation");
    expect(Object.keys(weak.fields)).toContain("password");
  });

  it("wishlist: add, list, remove", async () => {
    await wishlistApi.add(productId);
    expect((await wishlistApi.list()).results.map((x) => x.id)).toContain(productId);
    await wishlistApi.remove(productId);
    expect((await wishlistApi.list()).results.map((x) => x.id)).not.toContain(productId);
  });

  it("addresses, shipping, quote, order (idempotent) and order history", async () => {
    const a = await account.addAddress({
      recipient_name: "سارا تست",
      phone: "09120000000",
      country: "IR",
      city: "تهران",
      address_line1: "خیابان ولیعصر، پلاک ۱۲، واحد ۳",
      postal_code: "1234567890",
    });
    expect((await account.addresses()).results.map((x) => x.id)).toContain(a.id);
    const bad = (await account
      .addAddress({
        recipient_name: "x",
        phone: "1",
        country: "IR",
        city: "",
        address_line1: "",
        postal_code: "1",
      })
      .catch((e: unknown) => e)) as ApiError;
    expect(bad.kind).toBe("validation");
    expect(Object.keys(bad.fields).length).toBeGreaterThan(0);
    const m = await checkoutApi.shippingMethods({ country: "IR", city: "تهران" });
    expect(m.methods.length).toBeGreaterThan(0);
    const input = {
      address_id: a.id,
      shipping_method: m.methods[0]!.code,
      currency: "IRT" as const,
    };
    let co;
    try {
      co = await checkoutApi.create(input);
    } catch (e) {
      if (e instanceof ApiError && e.code === "price_unavailable") {
        console.warn("[live] checkout skipped: pricing engine not configured (price_unavailable)");
        return;
      }
      throw e;
    }
    const preview = await checkoutApi.preview(input);
    expect(Number(preview.totals.total.amount)).toBe(Number(co.totals.total.amount));
    const k = key();
    const o1 = await checkoutApi.placeOrder(
      {
        checkout_id: co.id!,
        ...(co.totals.total_irr && { accepted_total_irr: co.totals.total_irr }),
      },
      k,
    );
    const o2 = await checkoutApi.placeOrder(
      {
        checkout_id: co.id!,
        ...(co.totals.total_irr && { accepted_total_irr: co.totals.total_irr }),
      },
      k,
    );
    expect(o2.orders.map((x) => x.id)).toEqual(o1.orders.map((x) => x.id)); // double submit cannot create two orders
    const list = await ordersApi.list();
    expect(list.results.map((x) => x.code)).toContain(o1.orders[0]!.code);
    const detail = await ordersApi.get(o1.orders[0]!.code);
    expect(detail.items.length).toBeGreaterThan(0);
    expect((await cartApi.get(null)).item_count).toBe(0); // the cart was spent by the order
  });

  it("AI assistant: chat, comparison, history", async () => {
    const list = (await catalog.products({ page_size: 2 })).results;
    const chat = await aiApi.chat({ message: "یه کتونی زیر ۵ میلیون پیشنهاد بده" });
    expect(chat.assistant_message.length).toBeGreaterThan(0);
    const cmp = await aiApi.chat({
      message: "مقایسه کن",
      conversation_id: chat.conversation_id,
      product_references: list.map((x) => ({ source: "maral", id: x.id })),
    });
    expect(cmp.comparison).toBeTruthy();
    const conv = await aiApi.conversation(chat.conversation_id);
    expect(conv.messages.length).toBeGreaterThanOrEqual(4);
  });

  it("logout ends the session and private endpoints answer 401", async () => {
    await account.logout();
    const e = (await account.me().catch((x: unknown) => x)) as ApiError;
    expect(e.kind).toBe("unauthorized");
    const o = (await ordersApi.list().catch((x: unknown) => x)) as ApiError;
    expect(o.kind).toBe("unauthorized");
    const bad = (await account.login(email, "wrong-password").catch((x: unknown) => x)) as ApiError;
    expect(bad.kind).toBe("unauthorized"); // wrong credentials: same kind, but the client does not announce a lost session
    expect((await account.login(email, password)).user.email).toBe(email);
    expect((await account.me()).email).toBe(email);
  });

  it("anonymous products still render (public catalogue)", async () => {
    expect(toProduct((await catalog.products({ page_size: 1 })).results[0]!).slug).toBeTruthy();
  });
});
