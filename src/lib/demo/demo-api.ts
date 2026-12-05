/** DEVELOPMENT-ONLY: serves the old mock catalogue through the same interface as the live catalogue source. */
import type { CatalogSource, FacetOption, FiltersView, ListResult } from "../data/catalog";
import type { ProductQuery } from "../api/types";
import { categoryImages, type Product, type ProductDetailView } from "../shop-data";
import { demoCategories, demoProducts } from "./demo-data";

const norm = (s: string) => s.toLowerCase();
const tick = <T>(v: T) => new Promise<T>((r) => setTimeout(() => r(v), 120));

function filtered(q: ProductQuery): Product[] {
  let r = demoProducts.filter(
    (p) =>
      (!q.category?.length || q.category.includes(p.category)) &&
      (!q.brand?.length || q.brand.includes(p.brandSlug)) &&
      (!q.source?.length || q.source.includes(p.source)) &&
      (!q.size?.length || p.sizes.some((s) => q.size!.includes(s.code))) &&
      (!q.color?.length || p.colors.some((c) => q.color!.includes(c.code))) &&
      (q.price_max === undefined || p.finalToman <= q.price_max) &&
      (!q.sale || p.discount > 0) &&
      (!q.available || p.available) &&
      (!q.is_new || p.isNew) &&
      (!q.q || norm(p.name + p.brand).includes(norm(q.q))),
  );
  if (q.sort === "price_asc") r = [...r].sort((a, b) => a.finalToman - b.finalToman);
  if (q.sort === "price_desc") r = [...r].sort((a, b) => b.finalToman - a.finalToman);
  if (q.sort === "new") r = [...r].sort((a, b) => Number(b.isNew) - Number(a.isNew));
  if (q.sort === "discount") r = [...r].sort((a, b) => b.discount - a.discount);
  return r;
}
const facet = (m: Map<string, FacetOption>) => [...m.values()];
function filters(): FiltersView {
  const cats = new Map<string, FacetOption>(),
    brands = new Map<string, FacetOption>(),
    sources = new Map<string, FacetOption>(),
    sizes = new Map<string, FacetOption>(),
    colors = new Map<string, FacetOption & { value: string }>();
  const bump = (m: Map<string, FacetOption>, code: string, name: string) =>
    m.set(code, { code, name, count: (m.get(code)?.count ?? 0) + 1 });
  for (const p of demoProducts) {
    bump(cats, p.category, p.categoryName);
    bump(brands, p.brandSlug, p.brand);
    bump(sources, p.source, p.sourceName);
    p.sizes.forEach((s) => bump(sizes, s.code, s.name));
    p.colors.forEach((c) =>
      colors.set(c.code, {
        code: c.code,
        name: c.name,
        value: c.value,
        count: (colors.get(c.code)?.count ?? 0) + 1,
      }),
    );
  }
  const prices = demoProducts.map((p) => p.finalToman);
  return {
    categories: facet(cats),
    brands: facet(brands),
    sources: facet(sources),
    sizes: facet(sizes),
    colors: [...colors.values()],
    price: { min: Math.min(...prices), max: Math.max(...prices) },
  };
}
const catViews = () =>
  demoCategories.map((c) => ({
    slug: c.id,
    name: c.label,
    description: c.desc,
    image: categoryImages[c.id] ?? null,
    count: demoProducts.filter((p) => p.category === c.id).length,
  }));

export const demoCatalog: CatalogSource = {
  homepage: () =>
    tick({
      categories: catViews(),
      brands: facet(
        filters().brands.reduce((m, b) => m.set(b.code, b), new Map<string, FacetOption>()),
      ).map((b) => ({ slug: b.code, name: b.name })),
      sources: [
        { code: "trendyol", name: "Trendyol", country: "TR" },
        { code: "namshi", name: "Namshi", country: "AE" },
      ],
      trending: demoProducts.filter((p) => p.discount > 0).slice(0, 8),
      newArrivals: demoProducts.filter((p) => p.isNew),
    }),
  list: (q): Promise<ListResult> => {
    const all = filtered(q),
      size = q.page_size ?? 12,
      page = q.page ?? 1;
    return tick({
      items: all.slice((page - 1) * size, page * size),
      count: all.length,
      page,
      hasNext: page * size < all.length,
    });
  },
  filters: () => tick(filters()),
  search: (q) => tick(filtered({ q }).slice(0, 5)),
  product: async (slug): Promise<ProductDetailView> => {
    const p = demoProducts.find((x) => x.slug === slug);
    if (!p) {
      const { ApiError } = await import("../api/errors");
      throw new ApiError({ kind: "not_found", status: 404 });
    }
    return tick({
      ...p,
      shortDescription: "",
      specifications: [{ label: "برند", value: p.brand }],
      variants: p.sizes.flatMap((s) =>
        p.colors.map((c) => ({
          id: `${p.id}-${s.code}-${c.code}`,
          sku: `${p.id}-${s.code}-${c.code}`,
          sizeCode: s.code,
          colorCode: c.code,
          available: p.available,
          availabilityStatus: p.availabilityStatus,
          finalToman: p.finalToman,
          listToman: p.priceToman,
          discount: p.discount,
          fulfillmentType: p.fulfillmentType,
          sourceName: p.sourceName,
          delivery: null,
        })),
      ),
      delivery:
        p.fulfillment === "stock"
          ? { min: 2, max: 4, unit: "working_days" }
          : { min: 14, max: 21, unit: "working_days" },
      reviews: { count: 0, average: null, items: [] },
      breadcrumb: [{ slug: p.category, name: p.categoryName }],
      related: demoProducts.filter((x) => x.category === p.category && x.id !== p.id).slice(0, 4),
      seo: {},
    });
  },
  recent: (ids) =>
    tick(ids.map((id) => demoProducts.find((p) => p.id === id)).filter((p): p is Product => !!p)),
  categories: () => tick(catViews()),
};
