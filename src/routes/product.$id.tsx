import { createFileRoute, Link, useNavigate } from "@tanstack/react-router";
import { Minus, Plus, Ruler, Star, Truck, X } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import {
  deliveryText,
  faDigits,
  formatDate,
  sourceLabel,
  type ProductDetailView,
} from "@/lib/shop-data";
import {
  FulfillmentBadge,
  PriceDisplay,
  ProductCard,
  WishlistButton,
} from "@/components/shop/ProductCard";
import { EmptyState, ErrorState } from "@/components/shop/States";
import { Skeleton } from "@/components/ui/skeleton";
import { isApiError } from "@/lib/api/errors";
import { useProduct, useRecent } from "@/lib/hooks";
import { useShop } from "@/lib/shop-store";
import { cn } from "@/lib/utils";

export const Route = createFileRoute("/product/$id")({
  // Product data is fetched in the browser (cookie-less SSR could not personalise it); the title is set once it arrives.
  head: () => ({ meta: [{ title: "محصول — مارال" }] }),
  component: ProductRoute,
});

function ProductSkeleton() {
  return (
    <div
      className="mx-auto max-w-7xl px-4 pt-10 md:px-6"
      role="status"
      aria-label="در حال بارگذاری"
    >
      <Skeleton className="h-3 w-64" />
      <div className="mt-6 grid gap-10 lg:grid-cols-[1.1fr_1fr]">
        <div className="flex gap-3 max-md:flex-col-reverse">
          <div className="flex gap-2 md:flex-col">
            {Array.from({ length: 3 }, (_, i) => (
              <Skeleton key={i} className="aspect-[3/4] w-20 rounded-xl" />
            ))}
          </div>
          <Skeleton className="aspect-[3/4] flex-1 rounded-3xl" />
        </div>
        <div className="space-y-6">
          <Skeleton className="h-6 w-1/3" />
          <Skeleton className="h-10 w-3/4" />
          <Skeleton className="h-8 w-1/2" />
          <Skeleton className="h-9 w-2/3" />
          <Skeleton className="h-12 w-full rounded-full" />
          <Skeleton className="h-14 w-full rounded-full" />
        </div>
      </div>
    </div>
  );
}

function ProductRoute() {
  const { id } = Route.useParams();
  const q = useProduct(id);
  if (q.isPending) return <ProductSkeleton />;
  if (q.isError) {
    if (isApiError(q.error) && q.error.kind === "not_found") {
      return (
        <div className="py-32 text-center">
          محصول پیدا نشد.{" "}
          <Link to="/shop" className="underline">
            بازگشت به فروشگاه
          </Link>
        </div>
      );
    }
    return (
      <div className="mx-auto max-w-7xl px-4 pt-10 md:px-6">
        <ErrorState error={q.error} onRetry={() => void q.refetch()} />
      </div>
    );
  }
  return <ProductPage key={q.data.id} p={q.data} />;
}

function ProductPage({ p }: { p: ProductDetailView }) {
  const { addToCart, pushRecent, recent } = useShop();
  const nav = useNavigate();
  const firstColor = p.colors.find((c) => c.available)?.code ?? p.colors[0]?.code ?? null;
  const [img, setImg] = useState(0);
  const [size, setSize] = useState<string | null>(null);
  const [color, setColor] = useState<string | null>(firstColor);
  const [qty, setQty] = useState(1);
  const [guide, setGuide] = useState(false);
  const [err, setErr] = useState(false);
  const [busy, setBusy] = useState(false);
  const [zoom, setZoom] = useState<{ x: number; y: number } | null>(null);
  const [tab, setTab] = useState<"desc" | "spec" | "rev">("desc");

  useEffect(() => {
    pushRecent(p.id);
  }, [p.id]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    document.title = p.seo.title ?? `${p.name} | ${p.brand} — مارال`;
  }, [p]);

  const recentIds = useMemo(() => recent.filter((x) => x !== p.id).slice(0, 4), [recent, p.id]);
  const recentQ = useRecent(recentIds);

  // Which size/colour combinations can really be bought comes from the variant list, not from guesses.
  const variantFor = (sizeCode: string | null, colorCode: string | null) =>
    p.variants.find(
      (v) =>
        (sizeCode === null || v.sizeCode === sizeCode || v.sizeCode === null) &&
        (colorCode === null || v.colorCode === colorCode || v.colorCode === null),
    );
  const sizeAvailable = (code: string) =>
    p.variants.some(
      (v) =>
        v.sizeCode === code &&
        (color === null || v.colorCode === color || v.colorCode === null) &&
        v.available,
    );
  const selected = size ? variantFor(size, color) : undefined;
  const shown = selected
    ? {
        ...p,
        finalToman: selected.finalToman,
        priceToman: selected.listToman,
        discount: selected.discount,
        priceRange: null,
      }
    : p;
  const available = selected ? selected.available : p.available;
  const eta = deliveryText(selected?.delivery ?? p.delivery);

  const add = async (buy?: boolean) => {
    if (p.sizes.length > 0 && !size) {
      setErr(true);
      return;
    }
    setBusy(true);
    const ok = await addToCart({ id: p.id, size, color, qty });
    setBusy(false);
    if (ok && buy) void nav({ to: "/checkout" });
  };
  const colorName = p.colors.find((c) => c.code === color)?.name ?? "";

  return (
    <div className="mx-auto max-w-7xl px-4 pt-10 md:px-6">
      <nav className="text-xs text-muted-foreground">
        <Link to="/">خانه</Link> /{" "}
        <Link to="/shop" search={{ cat: p.category }}>
          {p.categoryName}
        </Link>{" "}
        /{" "}
        <span className="text-foreground" dir="auto">
          {p.name}
        </span>
      </nav>
      <div className="mt-6 grid gap-10 lg:grid-cols-[1.1fr_1fr]">
        <div className="flex gap-3 max-md:flex-col-reverse">
          <div className="flex gap-2 md:flex-col">
            {p.images.map((src, i) => (
              <button
                key={i}
                onClick={() => setImg(i)}
                className={cn(
                  "w-20 overflow-hidden rounded-xl border-2 transition",
                  img === i ? "border-foreground" : "border-transparent opacity-60",
                )}
              >
                <img src={p.thumbs[i] ?? src} alt="" className="aspect-[3/4] object-cover" />
              </button>
            ))}
          </div>
          <div
            className="relative flex-1 cursor-zoom-in overflow-hidden rounded-3xl bg-muted"
            onMouseMove={(e) => {
              const r = e.currentTarget.getBoundingClientRect();
              setZoom({
                x: ((e.clientX - r.left) / r.width) * 100,
                y: ((e.clientY - r.top) / r.height) * 100,
              });
            }}
            onMouseLeave={() => setZoom(null)}
          >
            {p.images[img] ? (
              <img
                src={p.images[img]}
                alt={p.name}
                className="aspect-[3/4] size-full object-cover transition-transform duration-300"
                style={
                  zoom
                    ? { transform: "scale(1.8)", transformOrigin: `${zoom.x}% ${zoom.y}%` }
                    : undefined
                }
              />
            ) : (
              <div className="aspect-[3/4]" />
            )}
            <WishlistButton id={p.id} className="absolute top-4 end-4 size-11" />
          </div>
        </div>

        <div className="space-y-6 lg:sticky lg:top-28 lg:self-start">
          <div>
            <p className="font-display text-xl text-muted-foreground" dir="auto">
              {p.brand}
            </p>
            <h1 className="mt-1 text-3xl font-semibold" dir="auto">
              {p.name}
            </h1>
            {p.isMachineTranslated && (
              <p className="mt-1 text-[11px] text-muted-foreground">ترجمه‌ی خودکار</p>
            )}
          </div>
          <div className="flex items-center gap-3">
            <PriceDisplay p={shown} large />
            {shown.discount > 0 && (
              <span className="rounded-full bg-ink px-3 py-1 text-xs text-ink-foreground">
                {faDigits(shown.discount)}٪ تخفیف
              </span>
            )}
          </div>
          <div className="flex flex-wrap gap-2">
            <FulfillmentBadge p={p} />
            <span className="rounded-full border px-3 py-1 text-xs">
              منبع: {sourceLabel(p.source, p.sourceName)}
            </span>
            <span
              className={cn(
                "rounded-full px-3 py-1 text-xs",
                available ? "bg-success/10 text-success" : "bg-destructive/10 text-destructive",
              )}
            >
              {available
                ? p.availabilityStatus === "unknown" && !selected
                  ? "قابل سفارش"
                  : "موجود"
                : "ناموجود"}
            </span>
          </div>

          {p.colors.length > 0 && (
            <div>
              <p className="mb-3 text-sm">
                رنگ:{" "}
                <span className="text-muted-foreground" dir="auto">
                  {colorName}
                </span>
              </p>
              <div className="flex gap-2">
                {p.colors.map((c) => (
                  <button
                    key={c.code}
                    aria-label={c.name}
                    disabled={!c.available}
                    onClick={() => {
                      setColor(c.code);
                      if (
                        size &&
                        !p.variants.some(
                          (v) =>
                            v.sizeCode === size &&
                            (v.colorCode === c.code || v.colorCode === null) &&
                            v.available,
                        )
                      )
                        setSize(null);
                    }}
                    className={cn(
                      "size-9 rounded-full border-2 ring-offset-2 ring-offset-background disabled:opacity-40",
                      color === c.code && "ring-2 ring-foreground",
                    )}
                    style={{ background: c.value }}
                  />
                ))}
              </div>
            </div>
          )}

          {p.sizes.length > 0 && (
            <div>
              <div className="mb-3 flex justify-between text-sm">
                <p>سایز</p>
                <button
                  onClick={() => setGuide(true)}
                  className="flex items-center gap-1 text-muted-foreground underline underline-offset-4"
                >
                  <Ruler className="size-3.5" /> راهنمای سایز
                </button>
              </div>
              <div className="flex flex-wrap gap-2">
                {p.sizes.map((z) => (
                  <button
                    key={z.code}
                    disabled={!sizeAvailable(z.code)}
                    onClick={() => {
                      setSize(z.code);
                      setErr(false);
                    }}
                    className={cn(
                      "min-w-12 rounded-full border px-4 py-2.5 text-sm transition disabled:opacity-40 disabled:line-through",
                      size === z.code
                        ? "border-foreground bg-foreground text-background"
                        : "hover:border-foreground",
                    )}
                  >
                    {z.name}
                  </button>
                ))}
              </div>
              {err && <p className="mt-2 text-xs text-destructive">لطفاً سایز را انتخاب کنید.</p>}
            </div>
          )}

          <div className="flex items-center gap-3">
            <div className="flex items-center gap-3 rounded-full border px-2 py-1.5">
              <button
                aria-label="افزایش"
                onClick={() => setQty(Math.min(10, qty + 1))}
                className="p-1.5"
              >
                <Plus className="size-4" />
              </button>
              <span className="w-5 text-center">{faDigits(qty)}</span>
              <button
                aria-label="کاهش"
                onClick={() => setQty(Math.max(1, qty - 1))}
                className="p-1.5"
              >
                <Minus className="size-4" />
              </button>
            </div>
            <button
              disabled={!available || busy}
              onClick={() => void add()}
              className="flex-1 rounded-full bg-primary py-4 text-sm font-medium text-primary-foreground transition hover:opacity-90 disabled:opacity-40"
            >
              {busy ? "در حال افزودن…" : "افزودن به سبد خرید"}
            </button>
          </div>
          <button
            disabled={!available || busy}
            onClick={() => void add(true)}
            className="w-full rounded-full border border-foreground py-4 text-sm font-medium transition hover:bg-foreground hover:text-background disabled:opacity-40"
          >
            خرید فوری
          </button>

          <div className="flex gap-3 rounded-2xl bg-card p-4 text-sm">
            <Truck className="size-5 shrink-0 text-accent" />
            <div>
              <p className="font-medium">زمان تخمینی تحویل</p>
              <p className="text-muted-foreground">
                {eta ?? "زمان تحویل پس از ثبت سفارش و بر اساس مقصد اعلام می‌شود."}
              </p>
            </div>
          </div>
        </div>
      </div>

      <section className="mt-20">
        <div className="flex gap-6 border-b text-sm">
          {(
            [
              ["desc", "توضیحات"],
              ["spec", "مشخصات"],
              ["rev", "نظرات"],
            ] as const
          ).map(([k, l]) => (
            <button
              key={k}
              onClick={() => setTab(k)}
              className={cn(
                "-mb-px border-b-2 pb-3",
                tab === k ? "border-foreground" : "border-transparent text-muted-foreground",
              )}
            >
              {l}
            </button>
          ))}
        </div>
        <div className="max-w-2xl py-6 leading-8 text-muted-foreground">
          {tab === "desc" && <p dir="auto">{p.description || p.shortDescription}</p>}
          {tab === "spec" && (
            <dl className="grid grid-cols-2 gap-y-2 text-sm">
              {[
                ["برند", p.brand],
                ["دسته", p.categoryName],
                ...(p.originalPrice > 0
                  ? [["قیمت مبدأ", `${faDigits(p.originalPrice)} ${p.originalCurrency}`]]
                  : []),
                ["نوع تأمین", p.fulfillment === "stock" ? "انبار" : "سفارش خارجی"],
                ["منبع", sourceLabel(p.source, p.sourceName)],
                ...p.specifications.map((x) => [x.label, x.value]),
              ].map(([a, b], i) => (
                <div key={`${a}-${i}`} className="contents">
                  <dt>{a}</dt>
                  <dd className="text-foreground" dir="auto">
                    {b}
                  </dd>
                </div>
              ))}
            </dl>
          )}
          {tab === "rev" &&
            (p.reviews.count === 0 ? (
              <EmptyState
                title="هنوز نظری ثبت نشده است"
                text="پس از خرید، اولین نفری باشید که نظر می‌دهد."
              />
            ) : (
              <div className="space-y-4">
                {p.reviews.average !== null && (
                  <p className="text-xs">
                    میانگین امتیاز: {faDigits(p.reviews.average)} از {faDigits(5)} (
                    {faDigits(p.reviews.count)} نظر)
                  </p>
                )}
                {p.reviews.items.map((r) => (
                  <div key={r.id} className="rounded-2xl bg-card p-4">
                    <div className="flex items-center gap-2 text-foreground">
                      <span className="text-sm font-medium" dir="auto">
                        {r.author_name || "مشتری مارال"}
                      </span>
                      <span className="flex">
                        {Array.from({ length: r.rating }).map((_, i) => (
                          <Star key={i} className="size-3 fill-accent text-accent" />
                        ))}
                      </span>
                      {r.verified_purchase && (
                        <span className="text-[10px] text-success">خرید تأییدشده</span>
                      )}
                      {r.created_at && (
                        <span className="ms-auto text-[10px] text-muted-foreground">
                          {formatDate(r.created_at)}
                        </span>
                      )}
                    </div>
                    {r.title && (
                      <p className="mt-1 text-sm font-medium" dir="auto">
                        {r.title}
                      </p>
                    )}
                    <p className="mt-1 text-sm" dir="auto">
                      {r.body}
                    </p>
                  </div>
                ))}
              </div>
            ))}
        </div>
      </section>

      {p.related.length > 0 && (
        <section className="mt-12">
          <h2 className="mb-6 text-2xl font-semibold">محصولات مرتبط</h2>
          <div className="grid grid-cols-2 gap-x-3 gap-y-8 md:grid-cols-4 md:gap-x-5">
            {p.related.slice(0, 4).map((x) => (
              <ProductCard key={x.id} p={x} />
            ))}
          </div>
        </section>
      )}
      {(recentQ.data?.length ?? 0) > 0 && (
        <section className="mt-16">
          <h2 className="mb-6 text-2xl font-semibold">بازدیدهای اخیر</h2>
          <div className="grid grid-cols-2 gap-x-3 gap-y-8 md:grid-cols-4 md:gap-x-5">
            {recentQ.data?.map((x) => (
              <ProductCard key={x.id} p={x} />
            ))}
          </div>
        </section>
      )}

      {guide && (
        <div
          className="fixed inset-0 z-[70] grid place-items-center p-4"
          onClick={() => setGuide(false)}
        >
          <div className="absolute inset-0 bg-ink/40 backdrop-blur-sm" />
          <div
            className="glass relative w-full max-w-md rounded-3xl bg-background/90 p-6 animate-in zoom-in-95"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="mb-4 flex justify-between">
              <h3 className="text-lg font-semibold">راهنمای سایز</h3>
              <button onClick={() => setGuide(false)} aria-label="بستن">
                <X className="size-5" />
              </button>
            </div>
            <table className="w-full text-center text-sm">
              <thead className="text-muted-foreground">
                <tr>
                  <th className="py-2">سایز</th>
                  <th>سینه (cm)</th>
                  <th>کمر (cm)</th>
                </tr>
              </thead>
              <tbody>
                {[
                  ["S", "۸۸", "۷۰"],
                  ["M", "۹۴", "۷۶"],
                  ["L", "۱۰۰", "۸۲"],
                  ["XL", "۱۰۶", "۸۸"],
                ].map((r) => (
                  <tr key={r[0]} className="border-t">
                    {r.map((c) => (
                      <td key={c} className="py-2">
                        {c}
                      </td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </div>
  );
}
