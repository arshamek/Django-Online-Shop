/** DEVELOPMENT-ONLY: canned addresses/orders/checkout so the demo UI can be walked through. No server involved. */
import type { CommerceSource } from "../data/commerce";
import type { ApiAddress, ApiCheckout, ApiOrderSummary } from "../api/types";
import { demoProducts, shippingFor } from "./demo-data";

const money = (n: number) => ({ amount: String(n), currency: "IRT" });
let addresses: ApiAddress[] = [
  {
    id: "a1",
    label: "خانه",
    recipient_name: "سارا محمدی",
    phone: "09120000000",
    country: "IR",
    province: "تهران",
    city: "تهران",
    address_line1: "خیابان ولیعصر، کوچه نمونه، پلاک ۱۲",
    postal_code: "1234567890",
    is_default: true,
  },
];
const orders: ApiOrderSummary[] = [
  {
    id: "o1",
    code: "MRL-482910",
    order_type: "DIRECT_INVENTORY",
    status: "DELIVERED",
    status_label: "تحویل شده",
    placed_at: "2026-10-04T08:00:00Z",
    item_count: 1,
    total: money(18_400_000),
    currency: "IRT",
  },
  {
    id: "o2",
    code: "MRL-519034",
    order_type: "PROXY_PURCHASE",
    status: "SHIPPED",
    status_label: "در حال ارسال از ترکیه",
    placed_at: "2026-10-24T08:00:00Z",
    item_count: 1,
    total: money(9_800_000),
    currency: "IRT",
  },
];
const wait = <T>(v: T) => new Promise<T>((r) => setTimeout(() => r(v), 150));
const cartLines = () => {
  try {
    const raw = JSON.parse(localStorage.getItem("maral-demo-cart") ?? "[]") as {
      id: string;
      qty: number;
    }[];
    return raw.flatMap((r) => {
      const p = demoProducts.find((x) => x.id === r.id);
      return p ? [{ p, qty: r.qty }] : [];
    });
  } catch {
    return [];
  }
};
const quote = (method: string, preview: boolean): ApiCheckout => {
  const lines = cartLines(),
    sub = lines.reduce((s, l) => s + l.p.finalToman * l.qty, 0);
  const ship = method === "express" ? 950_000 : shippingFor(sub);
  return {
    preview,
    currency: "IRT",
    has_estimated_costs: true,
    warnings: ["demo_data"],
    lines: lines.map((l) => ({
      variant_id: l.p.id,
      name: l.p.name,
      quantity: l.qty,
      unit_price: money(l.p.finalToman),
      line_total: money(l.p.finalToman * l.qty),
      fulfillment_type: l.p.fulfillmentType,
    })),
    shipping: {
      method,
      label: method === "express" ? "ارسال سریع" : "ارسال استاندارد",
      amount: money(ship),
      status: "estimated",
    },
    totals: {
      merchandise: money(sub),
      shipping: money(ship),
      total: money(sub + ship),
      total_irr: String((sub + ship) * 10),
    },
    ...(preview ? {} : { id: "demo-checkout", status: "open" }),
  };
};

export const demoCommerce: CommerceSource = {
  addresses: () => wait([...addresses]),
  addAddress: async (b) => {
    const a = {
      id: `a${Date.now()}`,
      label: b.label ?? "",
      province: b.province ?? "",
      district: "",
      address_line2: "",
      delivery_instructions: "",
      ...b,
      is_default: b.is_default ?? false,
    } as ApiAddress;
    addresses = [...addresses, a];
    return wait(a);
  },
  deleteAddress: async (id) => {
    addresses = addresses.filter((a) => a.id !== id);
    await wait(null);
  },
  shippingMethods: () =>
    wait({
      currency: "IRT",
      supported: true,
      methods: [
        {
          code: "standard",
          label: "ارسال استاندارد",
          fee: money(shippingFor(cartLines().reduce((s, l) => s + l.p.finalToman * l.qty, 0))),
          is_free: false,
        },
        { code: "express", label: "ارسال سریع", fee: money(950_000), is_free: false },
      ],
    }),
  preview: (b) => wait(quote(b.shipping_method, true)),
  create: (b) => wait(quote(b.shipping_method, false)),
  placeOrder: async () => {
    const code = `MRL-${Math.floor(100000 + Math.random() * 900000)}`;
    return wait({
      checkout_id: "demo-checkout",
      orders: [
        {
          id: code,
          code,
          order_type: "DEMO",
          status: "PENDING_PAYMENT",
          status_label: "سفارش آزمایشی",
          placed_at: new Date().toISOString(),
          item_count: 1,
          total: money(0),
          currency: "IRT",
        },
      ],
      payment: null,
      payment_error: "demo_mode",
    });
  },
  pay: () => wait({ id: "demo", status: "demo" }),
  orders: () => wait(orders),
  order: async (ref) => {
    const o = orders.find((x) => x.code === ref) ?? orders[0]!;
    return wait({
      ...o,
      items: [],
      shipping_address: {
        recipient_name: "سارا محمدی",
        city: "تهران",
        address_line1: "—",
        postal_code: "—",
      },
      totals: { items: o.total, shipping: money(0), total: o.total },
      actions: { can_cancel: false },
    } as never);
  },
};
