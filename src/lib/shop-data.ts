/**
 * View-model layer between the Django API and the (unchanged) storefront components.
 * Nothing in this file is mock data: the old hard-coded catalogue now lives in ./demo/demo-data.ts and is only
 * reachable through demo mode (see ./api/env.ts).
 */
import hero from "@/assets/hero.jpg";
import offer from "@/assets/offer.jpg";
import women from "@/assets/women.jpg";
import men from "@/assets/men.jpg";
import shoes from "@/assets/shoes.jpg";
import bag from "@/assets/bag.jpg";
import accessories from "@/assets/accessories.jpg";
import perfume from "@/assets/p-perfume.jpg";
import trench from "@/assets/p-trench.jpg";
import blackbag from "@/assets/p-blackbag.jpg";
import type { ApiProductCard, ApiProductDetail, ApiReview, Money } from "./api/types";

// Static art direction (hero, offer banner, category tiles): the API has no CMS/banner endpoint, see the report.
export const images = {
  hero,
  offer,
  women,
  men,
  shoes,
  bag,
  accessories,
  perfume,
  trench,
  blackbag,
};
export const categoryImages: Record<string, string> = {
  women,
  men,
  shoes,
  bags: bag,
  accessories,
  beauty: perfume,
};

export type Lang = "fa" | "en" | "ar" | "tr";
export type CategoryId = string; // category slug from the API
export type Fulfillment = "stock" | "order";

export interface SizeOpt {
  code: string;
  name: string;
  available: boolean;
}
export interface ColorOpt {
  code: string;
  name: string;
  value: string;
  available: boolean;
}

/** Card-level product, as every list/grid/cart-adjacent component sees it. All money values are whole Toman (IRT). */
export interface Product {
  id: string; // API uuid (used for wishlist/cart/AI references)
  slug: string; // route key: /product/$id receives the slug
  brand: string;
  brandSlug: string;
  name: string;
  originalPrice: number; // price at the source store, in originalCurrency
  originalCurrency: string;
  priceToman: number; // list price
  finalToman: number; // server-computed selling price; the browser never recomputes a price
  discount: number; // percent
  priceRange: { min: number; max: number } | null; // non-null when variants differ in price
  category: CategoryId;
  categoryName: string;
  source: string; // source code: maral | trendyol | namshi | ...
  sourceName: string;
  images: string[]; // full-size
  thumbs: string[]; // card-size (falls back to full-size)
  sizes: SizeOpt[];
  colors: ColorOpt[];
  available: boolean;
  availabilityStatus: string;
  fulfillment: Fulfillment;
  fulfillmentType: string;
  isNew: boolean;
  isMachineTranslated: boolean;
  description: string; // empty on cards; filled on the detail response
}

export interface VariantView {
  id: string;
  sku: string;
  sizeCode: string | null;
  colorCode: string | null;
  available: boolean;
  availabilityStatus: string;
  finalToman: number;
  listToman: number;
  discount: number;
  fulfillmentType: string;
  sourceName: string;
  delivery: { min: number | null; max: number | null; unit: string } | null;
}
export interface ProductDetailView extends Product {
  shortDescription: string;
  specifications: { label: string; value: string }[];
  variants: VariantView[];
  delivery: { min: number | null; max: number | null; unit: string } | null;
  reviews: { count: number; average: number | null; items: ApiReview[] };
  breadcrumb: { slug: string; name: string }[];
  related: Product[];
  seo: { title?: string | undefined; description?: string | undefined };
}

const amount = (m?: Money | null) => (m ? Number(m.amount) : 0);
const delivery = (
  d?: { min_days: number | null; max_days: number | null; unit?: string | undefined } | null,
) =>
  d && (d.min_days !== null || d.max_days !== null)
    ? { min: d.min_days, max: d.max_days, unit: d.unit ?? "working_days" }
    : null;

export function toProduct(c: ApiProductCard): Product {
  const imgs = c.images.length ? c.images : [];
  return {
    id: c.id,
    slug: c.slug,
    brand: c.brand.name,
    brandSlug: c.brand.slug,
    name: c.name,
    originalPrice: amount(c.price.original),
    originalCurrency: c.price.original?.currency ?? "",
    priceToman: amount(c.price.list),
    finalToman: amount(c.price.final),
    discount: c.price.discount_percent,
    priceRange: c.price.range
      ? { min: amount(c.price.range.min), max: amount(c.price.range.max) }
      : null,
    category: c.category.slug,
    categoryName: c.category.name,
    source: c.source.code,
    sourceName: c.source.name,
    images: imgs.map((i) => i.url),
    thumbs: imgs.map((i) => i.thumbnail_url || i.url),
    sizes: c.sizes.map((s) => ({ code: s.code, name: s.name, available: s.available })),
    colors: c.colors.map((k) => ({
      code: k.code,
      name: k.name,
      value: k.value ?? "oklch(0.8 0 0)",
      available: k.available,
    })),
    available: c.available,
    availabilityStatus: c.availability_status,
    fulfillment: c.fulfillment,
    fulfillmentType: c.fulfillment_type,
    isNew: c.is_new,
    isMachineTranslated: c.is_machine_translated ?? false,
    description: "",
  };
}

export function toProductDetail(d: ApiProductDetail): ProductDetailView {
  return {
    ...toProduct(d),
    description: d.description,
    shortDescription: d.short_description ?? "",
    specifications: d.specifications.map((s) => ({ label: s.label, value: s.value })),
    variants: d.variants.map((v) => ({
      id: v.id,
      sku: v.sku,
      sizeCode: v.size?.code ?? null,
      colorCode: v.color?.code ?? null,
      available: v.available,
      availabilityStatus: v.availability_status,
      finalToman: amount(v.price.final),
      listToman: amount(v.price.list),
      discount: v.price.discount_percent,
      fulfillmentType: v.fulfillment_type,
      sourceName: v.source.name,
      delivery: delivery(v.delivery_estimate),
    })),
    delivery: delivery(d.delivery_estimate),
    reviews: d.reviews,
    breadcrumb: d.category.breadcrumb ?? [],
    related: d.related.map(toProduct),
    seo: { title: d.seo?.title, description: d.seo?.description },
  };
}

/** The selling price the server computed. Kept as a function so existing components read the same way. */
export const finalPrice = (p: Product) => p.finalToman;

// ---- locale-aware formatting ----------------------------------------------------------------------------------
const LOCALES: Record<Lang, string> = { fa: "fa-IR", en: "en-US", ar: "ar-EG", tr: "tr-TR" };
const TOMAN: Record<Lang, string> = { fa: "تومان", ar: "تومان", en: "Toman", tr: "Toman" };
let currentLang: Lang = "fa";
/** Called by the store whenever the language changes, so plain helper functions follow it. */
export const setFormatLang = (l: Lang) => {
  currentLang = l;
};
export const getFormatLang = () => currentLang;

export const formatNumber = (n: number, lang: Lang = currentLang) =>
  new Intl.NumberFormat(LOCALES[lang]).format(n);
/** Digits in the active locale's numeral system (Persian/Arabic-Indic for fa/ar, Latin for en/tr). */
export const faDigits = (v: string | number, lang: Lang = currentLang) => {
  if (typeof v === "number") return formatNumber(v, lang);
  if (lang !== "fa" && lang !== "ar") return String(v);
  const set = lang === "fa" ? "۰۱۲۳۴۵۶۷۸۹" : "٠١٢٣٤٥٦٧٨٩";
  return String(v).replace(/\d/g, (d) => set[Number(d)] ?? d);
};
export const toman = (n: number, lang: Lang = currentLang) =>
  `${formatNumber(n, lang)} ${TOMAN[lang]}`;
export const formatDate = (iso: string, lang: Lang = currentLang) => {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  const tag = lang === "fa" ? "fa-IR-u-ca-persian" : LOCALES[lang];
  return new Intl.DateTimeFormat(tag, { year: "numeric", month: "long", day: "numeric" }).format(d);
};
export const sourceLabel = (code: string, name: string) => (code === "maral" ? "مارال" : name);
export const deliveryText = (
  d: { min: number | null; max: number | null; unit: string } | null,
  lang: Lang = currentLang,
) => {
  if (!d) return null;
  const unit = d.unit === "working_days" || d.unit === "business_days" ? "روز کاری" : "روز";
  const a = d.min ?? d.max,
    b = d.max ?? d.min;
  if (a === null || b === null) return null;
  return a === b
    ? `${formatNumber(a, lang)} ${unit}`
    : `${formatNumber(a, lang)} تا ${formatNumber(b, lang)} ${unit}`;
};

// Static navigation chrome (labels only; the products behind each link come from the API).
export const navCategories = [
  { label: "زنانه", cat: "women" as CategoryId },
  { label: "مردانه", cat: "men" as CategoryId },
  { label: "بچگانه", cat: undefined },
  { label: "کفش", cat: "shoes" as CategoryId },
  { label: "کیف و اکسسوری", cat: "bags" as CategoryId },
  { label: "آرایشی و بهداشتی", cat: "beauty" as CategoryId },
  { label: "برندها", cat: undefined },
  { label: "تخفیف‌ها", cat: undefined, sale: true },
];
