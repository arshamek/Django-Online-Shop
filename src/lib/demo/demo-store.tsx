/** DEVELOPMENT-ONLY demo store: the original localStorage cart/wishlist, on top of the demo catalogue. */
import { useCallback, useMemo, type ReactNode } from "react";
import { toast } from "sonner";
import {
  Ctx,
  EMPTY_TOTALS,
  usePersisted,
  useCommonState,
  type CartLine,
  type Store,
} from "../shop-store";
import { demoProducts, shippingFor } from "./demo-data";

interface Stored {
  id: string;
  size: string;
  color: string;
  qty: number;
}

export default function DemoShop({ children }: { children: ReactNode }) {
  const common = useCommonState();
  const [raw, setRaw] = usePersisted<Stored[]>("maral-demo-cart", []);
  const [wishlist, setWish] = usePersisted<string[]>("maral-demo-wish", []);

  const cart = useMemo<CartLine[]>(
    () =>
      raw.flatMap((r, i) => {
        const p = demoProducts.find((x) => x.id === r.id);
        if (!p) return [];
        return [
          {
            lineId: String(i),
            variantId: p.id,
            productId: p.id,
            slug: p.slug,
            name: p.name,
            brand: p.brand,
            image: p.thumbs[0] ?? null,
            size: p.sizes.find((s) => s.code === r.size)?.name ?? r.size,
            color: p.colors.find((c) => c.code === r.color)?.name ?? r.color,
            quantity: r.qty,
            unitPrice: p.finalToman,
            listUnitPrice: p.priceToman,
            lineTotal: p.finalToman * r.qty,
            available: p.available,
            issues: [],
            fulfillment: p.fulfillment,
          },
        ];
      }),
    [raw],
  );
  const totals = useMemo(() => {
    if (!cart.length) return EMPTY_TOTALS;
    const subtotal = cart.reduce((s, l) => s + l.lineTotal, 0),
      shipping = shippingFor(subtotal);
    return {
      subtotal,
      shipping,
      total: subtotal + shipping,
      count: cart.reduce((s, l) => s + l.quantity, 0),
      shippingFree: shipping === 0,
      shippingKnown: true,
      partial: false,
    };
  }, [cart]);

  const addToCart = useCallback(
    async (item: {
      id: string;
      size?: string | null | undefined;
      color?: string | null | undefined;
      qty: number;
    }) => {
      const p = demoProducts.find((x) => x.id === item.id);
      const size = item.size ?? p?.sizes[0]?.code ?? "",
        color = item.color ?? p?.colors[0]?.code ?? "";
      setRaw((c) => {
        const i = c.findIndex((x) => x.id === item.id && x.size === size && x.color === color);
        return i >= 0
          ? c.map((x, j) => (j === i ? { ...x, qty: x.qty + item.qty } : x))
          : [...c, { id: item.id, size, color, qty: item.qty }];
      });
      common.setCartOpen(true);
      return true;
    },
    [setRaw, common],
  );

  const value: Store = {
    ...common,
    cart,
    totals,
    cartStatus: "ready",
    cartError: null,
    cartWarnings: [],
    busyLines: new Set(),
    refreshCart: () => {},
    addToCart,
    updateQty: (id, qty) =>
      setRaw((c) => c.map((x, j) => (String(j) === id ? { ...x, qty: Math.max(1, qty) } : x))),
    removeItem: (id) => setRaw((c) => c.filter((_, j) => String(j) !== id)),
    cartConsumed: () => setRaw([]),
    wishlist,
    toggleWish: (id) => {
      setWish((w) => (w.includes(id) ? w.filter((x) => x !== id) : [...w, id]));
      toast("حالت نمایشی: ذخیره فقط در مرورگر شما انجام می‌شود.");
    },
  };
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}
