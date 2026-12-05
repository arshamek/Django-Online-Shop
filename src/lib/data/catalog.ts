/**
 * Catalogue data source. Components never talk to the client or to demo data directly: they call this module
 * (through the hooks in ./hooks.ts). In live mode every answer comes from Django; the demo branch is only
 * reachable in development with VITE_DEMO_MODE=true and no VITE_API_URL, and is dead-code-eliminated otherwise.
 */
import { catalog } from "../api/endpoints";
import type { ProductQuery } from "../api/types";
import {
  categoryImages,
  toProduct,
  toProductDetail,
  type Product,
  type ProductDetailView,
} from "../shop-data";
import { DEMO_MODE } from "../api/env";

export interface CategoryView {
  slug: string;
  name: string;
  description: string;
  image: string | null;
  count: number;
}
export interface HomeData {
  categories: CategoryView[];
  brands: { slug: string; name: string }[];
  sources: { code: string; name: string; country: string | null }[];
  trending: Product[];
  newArrivals: Product[];
}
export interface ListResult {
  items: Product[];
  count: number;
  page: number;
  hasNext: boolean;
}
export interface FacetOption {
  code: string;
  name: string;
  count: number;
}
export interface FiltersView {
  categories: FacetOption[];
  brands: FacetOption[];
  sources: FacetOption[];
  sizes: FacetOption[];
  colors: (FacetOption & { value: string })[];
  price: { min: number; max: number } | null;
}
type Sig = { signal?: AbortSignal | undefined };

const live = {
  async homepage(o: Sig): Promise<HomeData> {
    const h = await catalog.homepage(o);
    return {
      categories: h.categories.map((c) => ({
        slug: c.slug,
        name: c.name,
        description: c.description ?? "",
        image: c.image_url ?? categoryImages[c.slug] ?? null,
        count: c.product_count ?? 0,
      })),
      brands: h.brands.map((b) => ({ slug: b.slug, name: b.name })),
      sources: h.sources.map((s) => ({
        code: s.code,
        name: s.name,
        country: s.country_code ?? null,
      })),
      trending: h.trending.map(toProduct),
      newArrivals: h.new_arrivals.map(toProduct),
    };
  },
  async list(q: ProductQuery, o: Sig): Promise<ListResult> {
    const r = await catalog.products(q, o);
    return {
      items: r.results.map(toProduct),
      count: r.count,
      page: r.page,
      hasNext: r.next !== null,
    };
  },
  async filters(q: ProductQuery, o: Sig): Promise<FiltersView> {
    const f = await catalog.filters(q, o);
    const min = f.price_range.min !== null ? Number(f.price_range.min) : null;
    const max = f.price_range.max !== null ? Number(f.price_range.max) : null;
    return {
      categories: f.categories.map((x) => ({ code: x.slug, name: x.name, count: x.count })),
      brands: f.brands.map((x) => ({ code: x.slug, name: x.name, count: x.count })),
      sources: f.sources.map((x) => ({ code: x.code, name: x.name, count: x.count })),
      sizes: f.sizes.map((x) => ({ code: x.code, name: x.name, count: x.count })),
      colors: f.colors.map((x) => ({
        code: x.code,
        name: x.name,
        count: x.count,
        value: x.value ?? "oklch(0.8 0 0)",
      })),
      price: min !== null && max !== null ? { min, max } : null,
    };
  },
  async search(q: string, o: Sig): Promise<Product[]> {
    return (await catalog.search(q, 5, o)).results.map(toProduct);
  },
  async product(slug: string, o: Sig): Promise<ProductDetailView> {
    return toProductDetail(await catalog.product(slug, o));
  },
  async recent(ids: string[], o: Sig): Promise<Product[]> {
    if (!ids.length) return [];
    return (await catalog.recentlyViewed(ids, o)).results.map(toProduct);
  },
  async categories(o: Sig): Promise<CategoryView[]> {
    return (await catalog.categories(o)).results.map((c) => ({
      slug: c.slug,
      name: c.name,
      description: c.description ?? "",
      image: c.image_url ?? categoryImages[c.slug] ?? null,
      count: c.product_count ?? 0,
    }));
  },
};

export type CatalogSource = typeof live;
let demoPromise: Promise<CatalogSource> | null = null;

export async function source(): Promise<CatalogSource> {
  // `import.meta.env.DEV` is a literal at build time, so this whole branch (and ./demo/*) is removed from production bundles.
  if (import.meta.env.DEV && DEMO_MODE) {
    demoPromise ??= import("../demo/demo-api").then((m) => m.demoCatalog);
    return demoPromise;
  }
  return live;
}
