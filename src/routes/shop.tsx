import { createFileRoute, Link } from "@tanstack/react-router";
import { SlidersHorizontal, X } from "lucide-react";
import { useEffect, useState } from "react";
import { faDigits, sourceLabel, toman, type CategoryId } from "@/lib/shop-data";
import { ProductCard } from "@/components/shop/ProductCard";
import { EmptyState, ErrorState, ProductGridSkeleton } from "@/components/shop/States";
import { useCategories, useFilters, useProductList } from "@/lib/hooks";
import type { ProductQuery } from "@/lib/api/types";
import { cn } from "@/lib/utils";

interface Search {
  cat?: CategoryId | undefined;
  q?: string | undefined;
  brand?: string | undefined;
  source?: string | undefined;
  sale?: boolean | undefined;
  sort?: string | undefined;
}

export const Route = createFileRoute("/shop")({
  validateSearch: (s: Record<string, unknown>): Search => ({
    cat: typeof s["cat"] === "string" ? (s["cat"] as CategoryId) : undefined,
    q: typeof s["q"] === "string" ? s["q"] : undefined,
    brand: typeof s["brand"] === "string" ? s["brand"] : undefined,
    source: typeof s["source"] === "string" ? s["source"].toLowerCase() : undefined,
    sale: s["sale"] === true || s["sale"] === "true" ? true : undefined,
    sort: typeof s["sort"] === "string" ? s["sort"] : undefined,
  }),
  head: () => ({
    meta: [
      { title: "فروشگاه — MaralOnlineShop" },
      { name: "description", content: "کشف پوشاک، کفش، کیف و اکسسوری از برندهای بین‌المللی." },
      { property: "og:title", content: "فروشگاه مارال" },
      { property: "og:description", content: "محصولات منتخب از Trendyol و Namshi با قیمت تومانی." },
    ],
  }),
  component: Shop,
});

const PAGE_SIZE = 12;
const SORTS: Record<string, NonNullable<ProductQuery["sort"]>> = {
  popular: "popular",
  new: "new",
  low: "price_asc",
  high: "price_desc",
  discount: "discount",
};
function useDebounced<T>(v: T, ms: number) {
  const [d, setD] = useState(v);
  useEffect(() => {
    const t = setTimeout(() => setD(v), ms);
    return () => clearTimeout(t);
  }, [v, ms]);
  return d;
}

function Shop() {
  const s = Route.useSearch();
  const [cats, setCats] = useState<string[]>(s.cat ? [s.cat] : []);
  const [selBrands, setBrands] = useState<string[]>(s.brand ? [s.brand] : []);
  const [sources, setSources] = useState<string[]>(s.source ? [s.source] : []);
  const [sizes, setSizes] = useState<string[]>([]);
  const [colors, setColors] = useState<string[]>([]);
  const [maxPrice, setMax] = useState<number | null>(null); // null = no price limit
  const [onlySale, setSale] = useState(!!s.sale);
  const [onlyAvail, setAvail] = useState(false);
  const [sort, setSort] = useState(s.sort ?? "popular");
  const [drawer, setDrawer] = useState(false);

  // re-sync when the URL changes (e.g. via the header menu)
  const key = JSON.stringify(s);
  const [lastKey, setLastKey] = useState(key);
  if (key !== lastKey) {
    setLastKey(key);
    setCats(s.cat ? [s.cat] : []);
    setBrands(s.brand ? [s.brand] : []);
    setSources(s.source ? [s.source] : []);
    setSale(!!s.sale);
    if (s.sort) setSort(s.sort);
  }

  const debouncedMax = useDebounced(maxPrice, 350);
  const query: ProductQuery = {
    q: s.q,
    category: cats,
    brand: selBrands,
    source: sources,
    size: sizes,
    color: colors,
    price_max: debouncedMax ?? undefined,
    sale: onlySale,
    available: onlyAvail,
    sort: s.q && sort === "popular" ? "relevance" : (SORTS[sort] ?? "popular"),
    page_size: PAGE_SIZE,
  };
  const listQ = useProductList(query);
  const facetsQ = useFilters({ q: s.q }); // unfiltered facets: options stay put while the customer refines
  const catsQ = useCategories();
  const list = listQ.data?.pages.flatMap((pg) => pg.items) ?? [];
  const total = listQ.data?.pages[0]?.count ?? 0;
  const facets = facetsQ.data;

  const cat = catsQ.data?.find((c) => c.slug === s.cat);
  const toggle = (arr: string[], set: (v: string[]) => void, v: string) =>
    set(arr.includes(v) ? arr.filter((x) => x !== v) : [...arr, v]);
  const priceMax = facets?.price?.max ?? 0;
  const priceMin = facets?.price ? Math.floor(facets.price.min / 1_000_000) * 1_000_000 : 0;
  const reset = () => {
    setCats([]);
    setBrands([]);
    setSources([]);
    setSizes([]);
    setColors([]);
    setMax(null);
    setSale(false);
    setAvail(false);
  };

  const filters = (
    <div className="space-y-7 text-sm">
      <Group t="دسته‌بندی">
        {facets?.categories.map((c) => (
          <Check
            key={c.code}
            on={cats.includes(c.code)}
            onClick={() => toggle(cats, setCats, c.code)}
          >
            {c.name}
          </Check>
        ))}
      </Group>
      <Group t="برند">
        {facets?.brands.map((b) => (
          <Check
            key={b.code}
            on={selBrands.includes(b.code)}
            onClick={() => toggle(selBrands, setBrands, b.code)}
          >
            <span className="font-display text-base" dir="auto">
              {b.name}
            </span>
          </Check>
        ))}
      </Group>
      <Group t="محدوده قیمت">
        {facets?.price && priceMax > priceMin ? (
          <>
            <input
              type="range"
              min={priceMin}
              max={priceMax}
              step={100_000}
              value={maxPrice ?? priceMax}
              onChange={(e) => setMax(+e.target.value >= priceMax ? null : +e.target.value)}
              className="w-full accent-[var(--accent)]"
              aria-label="حداکثر قیمت"
            />
            <p className="text-xs text-muted-foreground">تا {toman(maxPrice ?? priceMax)}</p>
          </>
        ) : (
          <p className="text-xs text-muted-foreground">{facetsQ.isPending ? "…" : "—"}</p>
        )}
      </Group>
      <Group t="سایز">
        <div className="flex flex-wrap gap-1.5">
          {facets?.sizes.map((z) => (
            <button
              key={z.code}
              onClick={() => toggle(sizes, setSizes, z.code)}
              className={cn(
                "rounded-full border px-3 py-1.5 text-xs",
                sizes.includes(z.code) && "border-foreground bg-foreground text-background",
              )}
            >
              {z.name}
            </button>
          ))}
        </div>
      </Group>
      <Group t="رنگ">
        <div className="flex flex-wrap gap-2">
          {facets?.colors.map((c) => (
            <button
              key={c.code}
              title={c.name}
              aria-label={c.name}
              onClick={() => toggle(colors, setColors, c.code)}
              className={cn(
                "size-8 rounded-full border-2 ring-offset-2 ring-offset-background transition",
                colors.includes(c.code) && "ring-2 ring-foreground",
              )}
              style={{ background: c.value }}
            />
          ))}
        </div>
      </Group>
      <Group t="منبع محصول">
        {facets?.sources.map((x) => (
          <Check
            key={x.code}
            on={sources.includes(x.code)}
            onClick={() => toggle(sources, setSources, x.code)}
          >
            {x.code === "maral" ? "انبار مارال" : sourceLabel(x.code, x.name)}
          </Check>
        ))}
      </Group>
      <Group t="وضعیت">
        <Check on={onlySale} onClick={() => setSale(!onlySale)}>
          فقط تخفیف‌دار
        </Check>
        <Check on={onlyAvail} onClick={() => setAvail(!onlyAvail)}>
          فقط کالاهای موجود
        </Check>
      </Group>
      <button
        onClick={reset}
        className="text-xs text-muted-foreground underline underline-offset-4"
      >
        پاک کردن فیلترها
      </button>
    </div>
  );

  return (
    <div className="mx-auto max-w-7xl px-4 pt-10 md:px-6">
      <nav className="text-xs text-muted-foreground">
        <Link to="/" className="hover:text-foreground">
          خانه
        </Link>{" "}
        / <span>فروشگاه</span>
        {cat && (
          <>
            {" "}
            /{" "}
            <span className="text-foreground" dir="auto">
              {cat.name}
            </span>
          </>
        )}
      </nav>
      <div className="mt-6 flex flex-wrap items-end justify-between gap-4 border-b pb-6">
        <div>
          <h1 className="text-3xl font-semibold md:text-5xl">
            {s.q ? `نتایج «${s.q}»` : (cat?.name ?? (onlySale ? "تخفیف‌ها" : "همه محصولات"))}
          </h1>
          <p className="mt-3 max-w-lg text-muted-foreground">
            {cat?.description ||
              "انتخاب‌های منتخب از فروشگاه‌های بین‌المللی، با قیمت نهایی به تومان."}
          </p>
        </div>
        <div className="flex items-center gap-3 text-sm">
          <span className="text-muted-foreground">
            {listQ.isPending ? "…" : `${faDigits(total)} محصول`}
          </span>
          <select
            value={sort}
            onChange={(e) => setSort(e.target.value)}
            aria-label="مرتب‌سازی"
            className="rounded-full border bg-card px-4 py-2.5 outline-none"
          >
            <option value="popular">محبوب‌ترین</option>
            <option value="new">جدیدترین</option>
            <option value="low">ارزان‌ترین</option>
            <option value="high">گران‌ترین</option>
            <option value="discount">بیشترین تخفیف</option>
          </select>
          <button
            onClick={() => setDrawer(true)}
            className="flex items-center gap-2 rounded-full border bg-card px-4 py-2.5 lg:hidden"
          >
            <SlidersHorizontal className="size-4" /> فیلتر
          </button>
        </div>
      </div>
      <div className="mt-8 grid gap-10 lg:grid-cols-[240px_1fr]">
        <aside className="hidden lg:block">{filters}</aside>
        <div>
          {listQ.isPending ? (
            <ProductGridSkeleton
              count={PAGE_SIZE}
              className="grid grid-cols-2 gap-x-3 gap-y-8 md:grid-cols-3 md:gap-x-5"
            />
          ) : listQ.isError ? (
            <ErrorState error={listQ.error} onRetry={() => void listQ.refetch()} />
          ) : list.length === 0 ? (
            <EmptyState
              title="محصولی پیدا نشد"
              text="محصولی با این فیلترها پیدا نشد."
              action={
                <button
                  onClick={reset}
                  className="rounded-full border px-8 py-3 text-sm hover:border-foreground"
                >
                  پاک کردن فیلترها
                </button>
              }
            />
          ) : (
            <div
              className={cn(
                "grid grid-cols-2 gap-x-3 gap-y-8 transition-opacity md:grid-cols-3 md:gap-x-5",
                listQ.isPlaceholderData && "opacity-60",
              )}
              aria-busy={listQ.isPlaceholderData}
            >
              {list.map((p) => (
                <ProductCard key={p.id} p={p} />
              ))}
            </div>
          )}
          {listQ.hasNextPage && (
            <div className="mt-12 text-center">
              <button
                disabled={listQ.isFetchingNextPage}
                onClick={() => void listQ.fetchNextPage()}
                className="rounded-full border px-8 py-3 text-sm hover:border-foreground disabled:opacity-60"
              >
                {listQ.isFetchingNextPage ? "در حال بارگذاری…" : "نمایش بیشتر"}
              </button>
            </div>
          )}
          {listQ.isFetchNextPageError && (
            <ErrorState compact error={listQ.error} onRetry={() => void listQ.fetchNextPage()} />
          )}
        </div>
      </div>
      {drawer && (
        <div className="fixed inset-0 z-[70] lg:hidden" onClick={() => setDrawer(false)}>
          <div className="absolute inset-0 bg-ink/30 backdrop-blur-sm" />
          <div
            className="glass absolute inset-x-2 bottom-2 max-h-[85vh] overflow-y-auto rounded-3xl bg-background/90 p-6 animate-in slide-in-from-bottom"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="mb-6 flex justify-between">
              <p className="text-lg font-semibold">فیلترها</p>
              <button onClick={() => setDrawer(false)} aria-label="بستن">
                <X className="size-5" />
              </button>
            </div>
            {filters}
            <button
              onClick={() => setDrawer(false)}
              className="mt-6 w-full rounded-full bg-primary py-3.5 text-primary-foreground"
            >
              نمایش {faDigits(total)} محصول
            </button>
          </div>
        </div>
      )}
    </div>
  );
}

function Group({ t, children }: { t: string; children: React.ReactNode }) {
  return (
    <div>
      <p className="mb-3 font-semibold">{t}</p>
      <div className="space-y-2">{children}</div>
    </div>
  );
}
function Check({
  on,
  onClick,
  children,
}: {
  on: boolean;
  onClick: () => void;
  children: React.ReactNode;
}) {
  return (
    <button onClick={onClick} className="flex w-full items-center gap-2.5 text-start">
      <span
        className={cn(
          "grid size-4 place-items-center rounded border transition",
          on && "border-foreground bg-foreground",
        )}
      >
        {on && <span className="size-1.5 rounded-full bg-background" />}
      </span>
      <span className={on ? "text-foreground" : "text-muted-foreground"}>{children}</span>
    </button>
  );
}
