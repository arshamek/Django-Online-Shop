import { Link } from "@tanstack/react-router";
import { Minus, Plus, ShoppingBag, Trash2, X } from "lucide-react";
import { useEffect } from "react";
import { faDigits, toman } from "@/lib/shop-data";
import { ErrorState } from "@/components/shop/States";
import { Skeleton } from "@/components/ui/skeleton";
import { useShop } from "@/lib/shop-store";
import { cn } from "@/lib/utils";

export function CartDrawer() {
  const {
    cart,
    cartOpen,
    setCartOpen,
    updateQty,
    removeItem,
    totals,
    cartStatus,
    cartError,
    cartWarnings,
    busyLines,
    refreshCart,
  } = useShop();
  // Re-price and re-validate against the server every time the drawer opens (stock and prices move).
  useEffect(() => {
    if (cartOpen && cart.length > 0) refreshCart();
  }, [cartOpen]); // eslint-disable-line react-hooks/exhaustive-deps
  return (
    <div className={cn("fixed inset-0 z-[60] transition", cartOpen ? "visible" : "invisible")}>
      <div
        onClick={() => setCartOpen(false)}
        className={cn(
          "absolute inset-0 bg-ink/30 backdrop-blur-sm transition-opacity duration-300",
          cartOpen ? "opacity-100" : "opacity-0",
        )}
      />
      <aside
        className={cn(
          "glass absolute inset-y-2 start-2 flex w-[calc(100%-1rem)] max-w-md flex-col rounded-3xl bg-background/80 transition-transform duration-500 ease-out",
          cartOpen ? "translate-x-0" : "translate-x-[110%]",
        )}
        aria-label="سبد خرید"
      >
        <header className="flex items-center justify-between border-b p-5">
          <h2 className="text-lg font-semibold">
            سبد خرید <span className="text-muted-foreground">({faDigits(totals.count)})</span>
          </h2>
          <button
            onClick={() => setCartOpen(false)}
            aria-label="بستن"
            className="grid size-9 place-items-center rounded-full hover:bg-muted"
          >
            <X className="size-4" />
          </button>
        </header>
        <div className="flex-1 space-y-4 overflow-y-auto p-5">
          {cartStatus === "error" && cart.length === 0 && (
            <ErrorState compact error={cartError} onRetry={refreshCart} />
          )}
          {cartStatus === "loading" &&
            cart.length === 0 &&
            Array.from({ length: 2 }, (_, i) => (
              <Skeleton key={i} className="h-28 w-full rounded-2xl" />
            ))}
          {cartStatus === "ready" && cart.length === 0 && (
            <div className="flex h-full flex-col items-center justify-center gap-3 text-center text-muted-foreground">
              <ShoppingBag className="size-10 stroke-1" />
              <p>سبد خرید شما خالی است.</p>
              <Link
                to="/shop"
                onClick={() => setCartOpen(false)}
                className="text-sm text-foreground underline underline-offset-4"
              >
                شروع خرید
              </Link>
            </div>
          )}
          {cartStatus === "error" && cart.length > 0 && (
            <ErrorState
              compact
              error={cartError}
              onRetry={refreshCart}
              title="به‌روزرسانی سبد انجام نشد"
            />
          )}
          {cartWarnings.length > 0 && (
            <p className="rounded-2xl bg-accent/10 p-3 text-xs text-foreground">
              {cartWarnings.join(" · ")}
            </p>
          )}
          {cart.map((c) => {
            const busy = busyLines.has(c.lineId);
            return (
              <div
                key={c.lineId}
                className={cn(
                  "flex gap-4 rounded-2xl bg-card/70 p-3 transition-opacity",
                  busy && "opacity-60",
                )}
                aria-busy={busy}
              >
                {c.image ? (
                  <img src={c.image} alt={c.name} className="h-28 w-20 rounded-xl object-cover" />
                ) : (
                  <div className="h-28 w-20 rounded-xl bg-muted" />
                )}
                <div className="flex flex-1 flex-col gap-1 text-sm">
                  <p className="font-display text-muted-foreground" dir="auto">
                    {c.brand}
                  </p>
                  <Link
                    to="/product/$id"
                    params={{ id: c.slug }}
                    onClick={() => setCartOpen(false)}
                    className="font-medium"
                    dir="auto"
                  >
                    {c.name}
                  </Link>
                  <p className="text-xs text-muted-foreground">
                    {c.size && <>سایز: {c.size}</>}
                    {c.size && c.color && " · "}
                    {c.color && <>رنگ: {c.color}</>}
                  </p>
                  <p className="text-xs text-muted-foreground">قیمت واحد: {toman(c.unitPrice)}</p>
                  {(!c.available || c.issues.length > 0) && (
                    <p className="text-xs text-destructive">
                      {c.issues.join(" · ") || "این کالا در حال حاضر موجود نیست."}
                    </p>
                  )}
                  <div className="mt-auto flex items-center justify-between">
                    <div className="flex items-center gap-2 rounded-full border px-1">
                      <button
                        aria-label="افزایش"
                        disabled={busy}
                        onClick={() => updateQty(c.lineId, c.quantity + 1)}
                        className="p-1.5 disabled:opacity-40"
                      >
                        <Plus className="size-3" />
                      </button>
                      <span className="w-4 text-center">{faDigits(c.quantity)}</span>
                      <button
                        aria-label="کاهش"
                        disabled={busy || c.quantity <= 1}
                        onClick={() => updateQty(c.lineId, c.quantity - 1)}
                        className="p-1.5 disabled:opacity-40"
                      >
                        <Minus className="size-3" />
                      </button>
                    </div>
                    <span className="font-semibold">{toman(c.lineTotal)}</span>
                  </div>
                </div>
                <button
                  aria-label="حذف"
                  disabled={busy}
                  onClick={() => removeItem(c.lineId)}
                  className="self-start text-muted-foreground hover:text-destructive disabled:opacity-40"
                >
                  <Trash2 className="size-4" />
                </button>
              </div>
            );
          })}
        </div>
        {cart.length > 0 && (
          <footer className="space-y-2 border-t p-5 text-sm">
            <Row k="جمع کالاها" v={toman(totals.subtotal)} />
            <Row
              k="هزینه ارسال (تخمینی)"
              v={
                !totals.shippingKnown
                  ? "در مرحله تسویه حساب"
                  : totals.shippingFree || !totals.shipping
                    ? "رایگان"
                    : toman(totals.shipping)
              }
            />
            <Row k="مبلغ تخمینی" v={toman(totals.total)} bold />
            <p className="text-[11px] text-muted-foreground">
              قیمت قطعی (شامل هزینه‌های ارسال و گمرک) در مرحله تسویه حساب محاسبه و تأیید می‌شود.
            </p>
            <Link
              to="/checkout"
              onClick={() => setCartOpen(false)}
              className="mt-3 block rounded-full bg-primary py-3.5 text-center font-medium text-primary-foreground transition hover:opacity-90"
            >
              ادامه و تسویه حساب
            </Link>
          </footer>
        )}
      </aside>
    </div>
  );
}

export function Row({ k, v, bold }: { k: string; v: string; bold?: boolean }) {
  return (
    <div className={cn("flex justify-between", bold && "pt-2 text-base font-semibold")}>
      <span className={bold ? "" : "text-muted-foreground"}>{k}</span>
      <span>{v}</span>
    </div>
  );
}
