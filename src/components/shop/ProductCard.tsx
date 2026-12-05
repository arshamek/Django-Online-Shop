import { Link } from "@tanstack/react-router";
import { Eye, Heart, ShoppingBag } from "lucide-react";
import { useState } from "react";
import { finalPrice, toman, faDigits, sourceLabel, type Product } from "@/lib/shop-data";
import { useShop } from "@/lib/shop-store";
import { cn } from "@/lib/utils";

export function PriceDisplay({ p, large }: { p: Product; large?: boolean }) {
  return (
    <div className="flex flex-wrap items-baseline gap-x-2">
      {p.priceRange && p.priceRange.min !== p.priceRange.max && (
        <span className="text-xs text-muted-foreground">از</span>
      )}
      <span className={cn("font-semibold text-foreground", large ? "text-2xl" : "text-sm")}>
        {toman(finalPrice(p))}
      </span>
      {p.discount > 0 && (
        <span className={cn("text-muted-foreground line-through", large ? "text-base" : "text-xs")}>
          {toman(p.priceToman)}
        </span>
      )}
    </div>
  );
}

export function SourceBadge({ p }: { p: Product }) {
  return (
    <span className="glass rounded-full px-2.5 py-1 text-[10px] font-medium text-foreground">
      {sourceLabel(p.source, p.sourceName)}
    </span>
  );
}

export function FulfillmentBadge({ p }: { p: Product }) {
  return p.fulfillment === "stock" ? (
    <span className="rounded-full bg-success/10 px-3 py-1 text-xs font-medium text-success">
      موجود در انبار مارال
    </span>
  ) : (
    <span className="rounded-full bg-accent/15 px-3 py-1 text-xs font-medium text-accent">
      قابل سفارش از فروشگاه خارجی
    </span>
  );
}

export function WishlistButton({ id, className }: { id: string; className?: string }) {
  const { wishlist, toggleWish } = useShop();
  const on = wishlist.includes(id);
  const [pop, setPop] = useState(0);
  return (
    <button
      aria-label={on ? "حذف از علاقه‌مندی‌ها" : "افزودن به علاقه‌مندی‌ها"}
      onClick={(e) => {
        e.preventDefault();
        e.stopPropagation();
        toggleWish(id);
        setPop((x) => x + 1);
      }}
      className={cn(
        "glass grid size-9 place-items-center rounded-full transition hover:scale-105",
        className,
      )}
    >
      <Heart
        key={pop}
        className={cn(
          "size-4",
          pop && "animate-heart",
          on ? "fill-destructive text-destructive" : "text-foreground",
        )}
      />
    </button>
  );
}

export function ProductCard({ p }: { p: Product }) {
  const { setQuickView } = useShop();
  return (
    <div className="group relative">
      <Link to="/product/$id" params={{ id: p.slug }} className="block">
        <div className="relative aspect-[3/4] overflow-hidden rounded-2xl bg-muted">
          {p.thumbs[0] && (
            <img
              src={p.thumbs[0]}
              alt={p.name}
              loading="lazy"
              width={768}
              height={1024}
              className="absolute inset-0 size-full object-cover transition duration-700 ease-out group-hover:scale-105 group-hover:opacity-0"
            />
          )}
          {p.thumbs[0] && (
            <img
              src={p.thumbs[1] ?? p.thumbs[0]}
              alt=""
              loading="lazy"
              width={768}
              height={1024}
              className="absolute inset-0 size-full scale-105 object-cover opacity-0 transition duration-700 ease-out group-hover:scale-100 group-hover:opacity-100"
            />
          )}
          <div className="absolute inset-x-3 top-3 flex items-start justify-between">
            <div className="flex flex-col items-start gap-1.5">
              {p.discount > 0 && (
                <span className="rounded-full bg-ink px-2.5 py-1 text-[10px] font-semibold text-ink-foreground">
                  {faDigits(p.discount)}٪ تخفیف
                </span>
              )}
              {p.isNew && (
                <span className="rounded-full bg-card px-2.5 py-1 text-[10px] font-semibold">
                  جدید
                </span>
              )}
            </div>
            <WishlistButton id={p.id} />
          </div>
          <div className="absolute bottom-3 start-3">
            <SourceBadge p={p} />
          </div>
          {!p.available && (
            <div className="absolute inset-0 grid place-items-center bg-background/50 text-sm font-medium">
              ناموجود
            </div>
          )}
          <button
            onClick={(e) => {
              e.preventDefault();
              setQuickView(p);
            }}
            className="glass absolute bottom-3 end-3 flex translate-y-2 items-center gap-1.5 rounded-full px-3 py-2 text-xs font-medium opacity-0 transition group-hover:translate-y-0 group-hover:opacity-100 max-md:hidden"
          >
            <Eye className="size-3.5" /> نمایش سریع
          </button>
        </div>
        <div className="mt-3 space-y-1 px-0.5">
          <p
            className="font-display text-sm tracking-wide text-muted-foreground"
            dir="auto"
            style={{ textAlign: "right" }}
          >
            {p.brand}
          </p>
          <h3 className="line-clamp-1 text-sm text-foreground" dir="auto">
            {p.name}
          </h3>
          <PriceDisplay p={p} />
        </div>
      </Link>
    </div>
  );
}

export function QuickView() {
  const { quickView: p, setQuickView, addToCart } = useShop();
  const [size, setSize] = useState<string | null>(null);
  const [color, setColor] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  if (!p) return null;
  const chosenSize = size ?? p.sizes.find((s) => s.available)?.code ?? null;
  const chosenColor = color ?? p.colors.find((c) => c.available)?.code ?? null;
  const add = async () => {
    setBusy(true);
    const ok = await addToCart({ id: p.id, size: chosenSize, color: chosenColor, qty: 1 });
    setBusy(false);
    if (ok) setQuickView(null);
  };
  return (
    <div
      className="fixed inset-0 z-[70] grid place-items-center p-4 animate-in fade-in"
      onClick={() => setQuickView(null)}
    >
      <div className="absolute inset-0 bg-ink/40 backdrop-blur-sm" />
      <div
        className="glass relative grid w-full max-w-3xl overflow-hidden rounded-3xl bg-card md:grid-cols-2 animate-in zoom-in-95"
        onClick={(e) => e.stopPropagation()}
      >
        {p.images[0] ? (
          <img
            src={p.images[0]}
            alt={p.name}
            className="aspect-[3/4] size-full object-cover max-md:max-h-72"
          />
        ) : (
          <div className="aspect-[3/4] bg-muted max-md:max-h-72" />
        )}
        <div className="flex flex-col gap-4 p-6">
          <button
            onClick={() => setQuickView(null)}
            className="self-end text-sm text-muted-foreground hover:text-foreground"
          >
            بستن ✕
          </button>
          <p className="font-display text-lg text-muted-foreground" dir="auto">
            {p.brand}
          </p>
          <h3 className="text-xl font-semibold" dir="auto">
            {p.name}
          </h3>
          <PriceDisplay p={p} large />
          <FulfillmentBadge p={p} />
          <div className="flex flex-wrap gap-2">
            {p.sizes.map((s) => (
              <button
                key={s.code}
                disabled={!s.available}
                onClick={() => setSize(s.code)}
                className={cn(
                  "min-w-11 rounded-full border px-3 py-2 text-xs transition disabled:opacity-40 disabled:line-through",
                  chosenSize === s.code
                    ? "border-foreground bg-foreground text-background"
                    : "hover:border-foreground",
                )}
              >
                {s.name}
              </button>
            ))}
          </div>
          {p.colors.length > 1 && (
            <div className="flex flex-wrap gap-2">
              {p.colors.map((c) => (
                <button
                  key={c.code}
                  disabled={!c.available}
                  title={c.name}
                  aria-label={c.name}
                  onClick={() => setColor(c.code)}
                  className={cn(
                    "size-8 rounded-full border-2 ring-offset-2 ring-offset-background transition disabled:opacity-40",
                    chosenColor === c.code && "ring-2 ring-foreground",
                  )}
                  style={{ background: c.value }}
                />
              ))}
            </div>
          )}
          <div className="mt-auto flex gap-2">
            <button
              disabled={!p.available || busy}
              onClick={() => void add()}
              className="flex flex-1 items-center justify-center gap-2 rounded-full bg-primary py-3 text-sm font-medium text-primary-foreground transition hover:opacity-90 disabled:opacity-40"
            >
              <ShoppingBag className="size-4" />{" "}
              {!p.available ? "ناموجود" : busy ? "در حال افزودن…" : "افزودن به سبد"}
            </button>
            <Link
              to="/product/$id"
              params={{ id: p.slug }}
              onClick={() => setQuickView(null)}
              className="rounded-full border px-4 py-3 text-sm hover:border-foreground"
            >
              جزئیات
            </Link>
          </div>
        </div>
      </div>
    </div>
  );
}
