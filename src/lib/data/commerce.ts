/** Addresses, shipping, checkout and orders. Live = Django; the demo twin is dev-only (see api/env.ts). */
import { account, checkoutApi, ordersApi } from "../api/endpoints";
import { DEMO_MODE } from "../api/env";
import type {
  AddressInput,
  ApiAddress,
  ApiCheckout,
  ApiOrderCreated,
  ApiOrderDetail,
  ApiOrderSummary,
  ApiShippingMethods,
  CheckoutInput,
} from "../api/types";

type Sig = { signal?: AbortSignal | undefined };
export interface CommerceSource {
  addresses(o?: Sig): Promise<ApiAddress[]>;
  addAddress(b: AddressInput): Promise<ApiAddress>;
  deleteAddress(id: string): Promise<void>;
  shippingMethods(a: { country: string; city?: string }, o?: Sig): Promise<ApiShippingMethods>;
  preview(b: CheckoutInput, o?: Sig): Promise<ApiCheckout>;
  create(b: CheckoutInput): Promise<ApiCheckout>;
  placeOrder(
    b: { checkout_id: string; accepted_total_irr?: string },
    key: string,
  ): Promise<ApiOrderCreated>;
  pay(
    checkoutId: string,
    key: string,
  ): Promise<{ id: string; status: string; redirect_url?: string | null | undefined }>;
  orders(o?: Sig): Promise<ApiOrderSummary[]>;
  order(ref: string, o?: Sig): Promise<ApiOrderDetail>;
}

const live: CommerceSource = {
  addresses: async (o) => (await account.addresses(o)).results,
  addAddress: (b) => account.addAddress(b),
  deleteAddress: (id) => account.deleteAddress(id),
  shippingMethods: (a, o) => checkoutApi.shippingMethods(a, o),
  preview: (b, o) => checkoutApi.preview(b, o),
  create: (b) => checkoutApi.create(b),
  placeOrder: (b, key) => checkoutApi.placeOrder({ ...b, initiate_payment: true }, key),
  pay: (id, key) => checkoutApi.pay(id, key),
  orders: async (o) => (await ordersApi.list(o)).results,
  order: (ref, o) => ordersApi.get(ref, o),
};

let demo: Promise<CommerceSource> | null = null;
export async function commerce(): Promise<CommerceSource> {
  if (import.meta.env.DEV && DEMO_MODE) {
    demo ??= import("../demo/demo-commerce").then((m) => m.demoCommerce);
    return demo;
  }
  return live;
}

/** Latin digits for anything sent to the server (customers type Persian/Arabic-Indic digits). */
export const toLatinDigits = (s: string) =>
  s
    .replace(/[۰-۹]/g, (d) => String(d.charCodeAt(0) - 0x06f0))
    .replace(/[٠-٩]/g, (d) => String(d.charCodeAt(0) - 0x0660));
