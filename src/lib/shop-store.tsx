import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "@tanstack/react-router";
import {
  createContext,
  lazy,
  Suspense,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { toast } from "sonner";
import { account, cartApi, wishlistApi } from "./api/endpoints";
import { setApiLanguage } from "./api/client";
import { DATA_MODE } from "./api/env";
import { ApiError, errorText, isApiError } from "./api/errors";
import type { ApiCart } from "./api/types";
import { useAuth } from "./auth";
import { clearGuestToken, readGuestToken, saveGuestToken } from "./guest";
import { setFormatLang, type Lang, type Product } from "./shop-data";

export type { Lang };

export interface CartLine {
  lineId: string;
  variantId: string;
  productId: string;
  slug: string;
  name: string;
  brand: string;
  image: string | null;
  size: string;
  color: string;
  quantity: number;
  unitPrice: number;
  lineTotal: number;
  listUnitPrice: number;
  available: boolean;
  issues: string[];
  fulfillment: "stock" | "order";
}
export interface CartTotals {
  subtotal: number;
  shipping: number;
  total: number;
  count: number;
  shippingFree: boolean;
  shippingKnown: boolean;
  partial: boolean;
}
export type CartStatus = "loading" | "ready" | "error";
export interface AddItem {
  id: string;
  size?: string | null | undefined;
  color?: string | null | undefined;
  qty: number;
}

export interface Store {
  cart: CartLine[];
  totals: CartTotals;
  cartStatus: CartStatus;
  cartError: ApiError | null;
  cartWarnings: string[];
  busyLines: ReadonlySet<string>;
  refreshCart: () => void;
  addToCart: (item: AddItem) => Promise<boolean>;
  updateQty: (lineId: string, qty: number) => void;
  removeItem: (lineId: string) => void;
  /** Called after an order is placed: the server already spent the cart, we just drop the cached copy. */
  cartConsumed: () => void;
  wishlist: string[];
  toggleWish: (id: string) => void;
  recent: string[];
  pushRecent: (id: string) => void;
  lang: Lang;
  setLang: (l: Lang) => void;
  cartOpen: boolean;
  chatOpen: boolean;
  quickView: Product | null;
  setCartOpen: (v: boolean) => void;
  setChatOpen: (v: boolean) => void;
  setQuickView: (p: Product | null) => void;
}

export const Ctx = createContext<Store | null>(null);
export const EMPTY_TOTALS: CartTotals = {
  subtotal: 0,
  shipping: 0,
  total: 0,
  count: 0,
  shippingFree: false,
  shippingKnown: false,
  partial: false,
};

export function usePersisted<T>(key: string, init: T) {
  const [v, setV] = useState<T>(init);
  const [ready, setReady] = useState(false);
  useEffect(() => {
    try {
      const s = localStorage.getItem(key);
      if (s) setV(JSON.parse(s));
    } catch {
      /* ignore */
    }
    setReady(true);
  }, [key]);
  useEffect(() => {
    if (ready) {
      try {
        localStorage.setItem(key, JSON.stringify(v));
      } catch {
        /* ignore */
      }
    }
  }, [key, v, ready]);
  return [v, setV] as const;
}

const notice = (n: string | { code: string; message?: string | undefined }) =>
  typeof n === "string" ? n : (n.message ?? n.code);
const money = (m: { amount: string }) => Number(m.amount);

export function mapCart(c: ApiCart | null): {
  lines: CartLine[];
  totals: CartTotals;
  warnings: string[];
} {
  if (!c) return { lines: [], totals: EMPTY_TOTALS, warnings: [] };
  const ship = c.totals.shipping_estimate;
  return {
    lines: c.items.map((i) => ({
      lineId: i.line_id,
      variantId: i.variant_id,
      productId: i.product.id,
      slug: i.product.slug,
      name: i.product.name,
      brand: i.product.brand,
      image: i.product.image,
      size: i.size?.name ?? "",
      color: i.color?.name ?? "",
      quantity: i.quantity,
      unitPrice: money(i.unit_price),
      listUnitPrice: money(i.list_unit_price),
      lineTotal: money(i.line_total),
      available: i.available,
      issues: i.issues.map(notice),
      fulfillment: i.fulfillment === "stock" ? "stock" : "order",
    })),
    totals: {
      subtotal: money(c.totals.subtotal),
      shipping: ship ? money(ship.amount) : 0,
      total: money(c.totals.total),
      count: c.item_count,
      shippingFree: ship?.is_free ?? false,
      shippingKnown: ship !== null,
      partial: c.totals.total_is_partial,
    },
    warnings: (c.warnings ?? []).map(notice),
  };
}

/** State that does not depend on live/demo: language, overlays, recently viewed ids. */
export function useCommonState() {
  const qc = useQueryClient();
  const auth = useAuth();
  const [lang, setLangState] = usePersisted<Lang>("maral-lang", "fa");
  const [recent, setRecent] = usePersisted<string[]>("maral-recent", []);
  const [cartOpen, setCartOpen] = useState(false);
  const [chatOpen, setChatOpen] = useState(false);
  const [quickView, setQuickView] = useState<Product | null>(null);

  useEffect(() => {
    setFormatLang(lang);
    setApiLanguage(lang);
    if (typeof document !== "undefined") document.documentElement.lang = lang; // direction stays RTL: it is the shell's identity
  }, [lang]);

  const setLang = useCallback(
    (l: Lang) => {
      setLangState(l);
      if (auth.user && DATA_MODE === "live" && auth.user.profile.language !== l) {
        void account
          .update({ language: l })
          .then(auth.updateUser)
          .catch(() => {
            /* preference sync is best-effort */
          });
      }
      void qc.invalidateQueries({ queryKey: ["catalog"] });
    },
    [auth, qc, setLangState],
  );

  const pushRecent = useCallback(
    (id: string) => setRecent((r) => [id, ...r.filter((x) => x !== id)].slice(0, 8)),
    [setRecent],
  );
  return {
    lang,
    setLang,
    recent,
    pushRecent,
    cartOpen,
    setCartOpen,
    chatOpen,
    setChatOpen,
    quickView,
    setQuickView,
  };
}

/** Live cart + wishlist, backed by Django (guest cart by token, account cart by session). */
export function useLiveCommerce(lang: Lang, setCartOpen: (v: boolean) => void) {
  const qc = useQueryClient();
  const auth = useAuth();
  const nav = useNavigate();
  const userId = auth.user?.id ?? null;

  const [guestToken, setGuestToken] = useState<string | null>(null);
  useEffect(() => {
    setGuestToken(readGuestToken());
  }, [userId]);
  const [busy, setBusy] = useState<ReadonlySet<string>>(new Set());
  const markBusy = (id: string, on: boolean) =>
    setBusy((s) => {
      const n = new Set(s);
      if (on) n.add(id);
      else n.delete(id);
      return n;
    });

  const cartKey = useMemo(
    () => ["cart", lang, userId ?? "guest", userId ? "-" : (guestToken ?? "none")] as const,
    [lang, userId, guestToken],
  );
  const cartQuery = useQuery({
    queryKey: cartKey,
    enabled: auth.status !== "loading" && (userId !== null || guestToken !== null),
    retry: false,
    queryFn: async ({ signal }): Promise<ApiCart | null> => {
      try {
        return await cartApi.get(userId ? null : guestToken, { signal });
      } catch (e) {
        if (!userId && isApiError(e) && e.kind === "not_found") {
          clearGuestToken();
          setGuestToken(null);
          return null;
        }
        throw e;
      }
    },
  });
  const { lines, totals, warnings } = useMemo(
    () => mapCart(cartQuery.data ?? null),
    [cartQuery.data],
  );
  const cartStatus: CartStatus = cartQuery.isError
    ? "error"
    : cartQuery.isPending && cartQuery.fetchStatus !== "idle"
      ? "loading"
      : "ready";

  const run = useCallback(
    async (
      key: string | null,
      op: () => Promise<ApiCart>,
      onOk?: (c: ApiCart) => void,
    ): Promise<boolean> => {
      if (key) markBusy(key, true);
      try {
        const c = await op();
        qc.setQueryData(cartKey, c);
        onOk?.(c);
        return true;
      } catch (e) {
        toast.error(errorText(e));
        void qc.invalidateQueries({ queryKey: ["cart"] });
        return false;
      } finally {
        if (key) markBusy(key, false);
      }
    },
    [qc, cartKey],
  );

  const addToCart = useCallback(
    async (item: AddItem) => {
      if (DATA_MODE !== "live") {
        toast.error(errorText(new ApiError({ kind: "unconfigured" })));
        return false;
      }
      try {
        let token = userId ? null : guestToken;
        let key: readonly unknown[] = cartKey;
        if (!userId && !token) {
          // first anonymous add: the server mints the cart and its one-time token
          const created = await cartApi.create();
          token = created.guest_token ?? null;
          if (!token)
            throw new ApiError({ kind: "invalid_response", message: "guest_token missing" });
          saveGuestToken(token);
          key = ["cart", lang, "guest", token];
        }
        const cart = await cartApi.add(token, {
          product_id: item.id,
          size: item.size ?? null,
          color: item.color ?? null,
          quantity: item.qty,
        });
        qc.setQueryData(key, cart);
        if (token && token !== guestToken && !userId) setGuestToken(token);
        setCartOpen(true);
        return true;
      } catch (e) {
        toast.error(errorText(e));
        return false;
      }
    },
    [userId, guestToken, cartKey, lang, qc, setCartOpen],
  );

  const updateQty = useCallback(
    (lineId: string, qty: number) => {
      void run(lineId, () => cartApi.update(userId ? null : guestToken, lineId, Math.max(1, qty)));
    },
    [run, userId, guestToken],
  );
  const removeItem = useCallback(
    (lineId: string) => {
      void run(lineId, () => cartApi.remove(userId ? null : guestToken, lineId));
    },
    [run, userId, guestToken],
  );
  const refreshCart = useCallback(() => {
    void qc.invalidateQueries({ queryKey: ["cart"] });
  }, [qc]);
  const cartConsumed = useCallback(() => {
    qc.setQueryData(cartKey, null);
    void qc.invalidateQueries({ queryKey: ["cart"] });
    void qc.invalidateQueries({ queryKey: ["orders"] });
  }, [qc, cartKey]);

  // ---- wishlist (account only: the API has no guest wishlist) ----
  const wishQuery = useQuery({
    queryKey: ["wishlist", lang, userId],
    enabled: userId !== null && DATA_MODE === "live",
    retry: false,
    queryFn: ({ signal }) => wishlistApi.list({ signal }),
  });
  const [wishIds, setWishIds] = useState<string[]>([]);
  useEffect(() => {
    setWishIds(userId && wishQuery.data ? wishQuery.data.results.map((p) => p.id) : []);
  }, [wishQuery.data, userId]);
  const wishRef = useRef(wishIds);
  wishRef.current = wishIds;

  const toggleWish = useCallback(
    (id: string) => {
      if (!userId) {
        toast("برای ذخیره‌ی علاقه‌مندی‌ها وارد حساب کاربری شوید.", {
          action: {
            label: "ورود",
            onClick: () => {
              void nav({ to: "/account" });
            },
          },
        });
        return;
      }
      const had = wishRef.current.includes(id);
      setWishIds((w) => (had ? w.filter((x) => x !== id) : [...w, id])); // optimistic
      (had ? wishlistApi.remove(id) : wishlistApi.add(id))
        .then(() => qc.invalidateQueries({ queryKey: ["wishlist"] }))
        .catch((e: unknown) => {
          setWishIds((w) => (had ? [...w, id] : w.filter((x) => x !== id)));
          toast.error(errorText(e));
        });
    },
    [userId, nav, qc],
  );

  return {
    cart: lines,
    totals,
    cartStatus,
    cartError: cartQuery.error instanceof ApiError ? cartQuery.error : null,
    cartWarnings: warnings,
    busyLines: busy,
    refreshCart,
    addToCart,
    updateQty,
    removeItem,
    cartConsumed,
    wishlist: wishIds,
    toggleWish,
  };
}

// Demo mode (development only) lives in a separate chunk that production builds never include.
const DemoShop = import.meta.env.DEV ? lazy(() => import("./demo/demo-store")) : null;

function LiveShop({ children }: { children: ReactNode }) {
  const common = useCommonState();
  const commerce = useLiveCommerce(common.lang, common.setCartOpen);
  const value: Store = { ...common, ...commerce };
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

export function ShopProvider({ children }: { children: ReactNode }) {
  if (import.meta.env.DEV && DATA_MODE === "demo" && DemoShop) {
    return (
      <Suspense fallback={null}>
        <DemoShop>{children}</DemoShop>
      </Suspense>
    );
  }
  return <LiveShop>{children}</LiveShop>;
}

export function useShop() {
  const c = useContext(Ctx);
  if (!c) throw new Error("useShop outside provider");
  return c;
}
