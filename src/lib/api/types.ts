/** Public TypeScript types of the Django API (inferred from the runtime schemas, so they cannot drift apart). */
import type { z } from "zod";
import type * as S from "./schemas";

type T<K extends z.ZodTypeAny> = z.infer<K>;

export type Money = T<typeof S.MoneySchema>;
export type Currency = "IRT" | "IRR" | "TRY" | "USD" | "EUR" | "AED";
export type ApiImage = T<typeof S.ImageSchema>;
export type ApiProductCard = T<typeof S.ProductCardSchema>; // Product (list/search/related)
export type ApiProductDetail = T<typeof S.ProductDetailSchema>; // Product + variants + specifications
export type ApiProductVariant = T<typeof S.VariantSchema>; // ProductVariant
export type ApiPrice = T<typeof S.PriceSchema>; // Price
export type ApiReview = T<typeof S.ReviewSchema>;
export type ApiBrand = T<typeof S.BrandSchema>; // Brand
export type ApiCategory = T<typeof S.CategorySchema>; // Category
export type ApiHomepage = T<typeof S.HomepageSchema>;
export type ApiFilters = T<typeof S.FiltersSchema>;
export type ApiCart = T<typeof S.CartSchema>; // Cart
export type ApiCartItem = T<typeof S.CartItemSchema>; // CartItem
export type ApiUser = T<typeof S.UserSchema>; // Customer
export type ApiAddress = T<typeof S.AddressSchema>; // Address
export type ApiShippingMethods = T<typeof S.ShippingMethodsSchema>;
export type ApiCheckout = T<typeof S.CheckoutSchema>;
export type ApiOrderSummary = T<typeof S.OrderSummarySchema>; // Order (list)
export type ApiOrderDetail = T<typeof S.OrderDetailSchema>; // Order (detail)
export type ApiOrderItem = T<typeof S.OrderItemSchema>;
export type ApiOrderCreated = T<typeof S.OrderCreatedSchema>;
export type ApiPayment = T<typeof S.PaymentSchema>; // Payment
export type ApiAIProduct = T<typeof S.AIProductSchema>;
export type ApiAIChat = T<typeof S.AIChatSchema>; // AIMessage (assistant turn)
export type ApiAIConversation = T<typeof S.AIConversationSchema>; // AIConversation
export type Page<I> = {
  count: number;
  page: number;
  page_size: number;
  next: string | null;
  previous: string | null;
  results: I[];
};

export interface ProductQuery {
  q?: string | undefined;
  category?: string[] | undefined;
  brand?: string[] | undefined;
  source?: string[] | undefined;
  size?: string[] | undefined;
  color?: string[] | undefined;
  price_max?: number | undefined;
  price_min?: number | undefined;
  sale?: boolean | undefined;
  available?: boolean | undefined;
  is_new?: boolean | undefined;
  sort?: "popular" | "new" | "price_asc" | "price_desc" | "discount" | "relevance" | undefined;
  page?: number | undefined;
  page_size?: number | undefined;
}
export interface AddressInput {
  label?: string;
  recipient_name: string;
  phone: string;
  country: string;
  province?: string;
  city: string;
  address_line1: string;
  address_line2?: string;
  postal_code: string;
  delivery_instructions?: string;
  is_default?: boolean;
}
export interface CheckoutInput {
  address_id: string;
  shipping_method: string;
  currency?: Currency;
}
