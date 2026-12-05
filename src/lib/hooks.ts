import { keepPreviousData, useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { source, type ListResult } from "./data/catalog";
import type { ProductQuery } from "./api/types";
import { useShop } from "./shop-store";

/** All catalogue queries include the language: product text is localized by the backend (Accept-Language). */
export function useHome() {
  const { lang } = useShop();
  return useQuery({
    queryKey: ["catalog", "home", lang],
    queryFn: async ({ signal }) => (await source()).homepage({ signal }),
    staleTime: 60_000,
  });
}
export function useCategories() {
  const { lang } = useShop();
  return useQuery({
    queryKey: ["catalog", "categories", lang],
    queryFn: async ({ signal }) => (await source()).categories({ signal }),
    staleTime: 5 * 60_000,
  });
}
export function useProductList(q: ProductQuery) {
  const { lang } = useShop();
  return useInfiniteQuery({
    queryKey: ["catalog", "list", lang, q],
    initialPageParam: 1,
    queryFn: async ({ signal, pageParam }): Promise<ListResult> =>
      (await source()).list({ ...q, page: pageParam }, { signal }),
    getNextPageParam: (last) => (last.hasNext ? last.page + 1 : undefined),
    placeholderData: keepPreviousData,
    staleTime: 30_000,
  });
}
export function useFilters(q: ProductQuery) {
  const { lang } = useShop();
  return useQuery({
    queryKey: ["catalog", "filters", lang, q],
    queryFn: async ({ signal }) => (await source()).filters(q, { signal }),
    placeholderData: keepPreviousData,
    staleTime: 60_000,
  });
}
export function useSearch(term: string) {
  const { lang } = useShop();
  return useQuery({
    queryKey: ["catalog", "search", lang, term],
    enabled: term.trim().length >= 2,
    queryFn: async ({ signal }) => (await source()).search(term.trim(), { signal }),
    staleTime: 30_000,
  });
}
export function useProduct(slug: string) {
  const { lang } = useShop();
  return useQuery({
    queryKey: ["catalog", "product", lang, slug],
    queryFn: async ({ signal }) => (await source()).product(slug, { signal }),
    staleTime: 30_000,
    retry: (n, e) =>
      n < 1 && !(e instanceof Error && "kind" in e && (e as { kind: string }).kind === "not_found"),
  });
}
export function useRecent(ids: string[]) {
  const { lang } = useShop();
  return useQuery({
    queryKey: ["catalog", "recent", lang, ids],
    enabled: ids.length > 0,
    queryFn: async ({ signal }) => (await source()).recent(ids, { signal }),
    staleTime: 60_000,
  });
}

import { wishlistApi } from "./api/endpoints";
import { DATA_MODE } from "./api/env";
import { useAuth } from "./auth";
import { toProduct } from "./shop-data";

/** Saved products of the signed-in customer (account wishlist), or the demo list in demo mode. */
export function useWishlistProducts() {
  const { lang, wishlist } = useShop();
  const auth = useAuth();
  const live = DATA_MODE === "live";
  const liveQ = useQuery({
    queryKey: ["wishlist", lang, auth.user?.id ?? null],
    enabled: live && auth.user !== null,
    queryFn: ({ signal }) => wishlistApi.list({ signal }),
    select: (d) => d.results.map(toProduct),
  });
  const demoQ = useQuery({
    queryKey: ["catalog", "wish-demo", lang, wishlist],
    enabled: !live,
    queryFn: async ({ signal }) =>
      wishlist.length ? (await source()).recent(wishlist, { signal }) : [],
  });
  return live ? liveQ : demoQ;
}
