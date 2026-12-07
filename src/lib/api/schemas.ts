/**
 * Response contracts, written against the real Django responses (captured from the running backend and
 * cross-checked with the generated OpenAPI schema in docs/api/openapi.json).
 * Objects are `.passthrough()`: extra server fields are kept (never dropped), missing REQUIRED ones fail loudly.
 */
import { z } from "zod";

const obj = <T extends z.ZodRawShape>(shape: T) => z.object(shape).passthrough();

export const MoneySchema = obj({ amount: z.string(), currency: z.string() });
export const ImageSchema = obj({
  id: z.string().optional(),
  url: z.string(),
  thumbnail_url: z.string().nullable().optional(),
  alt: z.string().optional(),
  width: z.number().nullable().optional(),
  height: z.number().nullable().optional(),
  attribution: z.unknown().optional(),
});
export const SizeOptionSchema = obj({ code: z.string(), name: z.string(), available: z.boolean() });
export const ColorOptionSchema = obj({
  code: z.string(),
  name: z.string(),
  available: z.boolean(),
  value: z.string().nullable().optional(),
});
export const SourceSchema = obj({
  code: z.string(),
  name: z.string(),
  country_code: z.string().nullable().optional(),
  is_direct_inventory: z.boolean(),
});

export const PriceSchema = obj({
  original: MoneySchema.nullable().optional(),
  list: MoneySchema,
  final: MoneySchema,
  currency: z.string(),
  discount_percent: z.number(),
  range: obj({ min: MoneySchema, max: MoneySchema }).nullable().optional(),
  breakdown: z.unknown().optional(),
});

export const DeliveryEstimateSchema = obj({
  min_days: z.number().nullable(),
  max_days: z.number().nullable(),
  unit: z.string().optional(),
  status: z.string().optional(),
});

export const ProductCardSchema = obj({
  id: z.string(),
  slug: z.string(),
  name: z.string(),
  language: z.string().optional(),
  is_machine_translated: z.boolean().optional(),
  brand: obj({ id: z.string(), slug: z.string(), name: z.string() }),
  category: obj({ id: z.string(), slug: z.string(), name: z.string() }),
  images: z.array(ImageSchema),
  price: PriceSchema,
  source: SourceSchema,
  fulfillment_type: z.string(),
  fulfillment: z.enum(["stock", "order"]),
  available: z.boolean(),
  availability_status: z.string(),
  is_new: z.boolean(),
  sizes: z.array(SizeOptionSchema),
  colors: z.array(ColorOptionSchema),
});

export const VariantSchema = obj({
  id: z.string(),
  sku: z.string(),
  size: obj({ code: z.string(), name: z.string() }).nullable(),
  color: obj({
    code: z.string(),
    name: z.string(),
    value: z.string().nullable().optional(),
  }).nullable(),
  fulfillment_type: z.string(),
  source: SourceSchema,
  available: z.boolean(),
  availability_status: z.string(),
  price: PriceSchema,
  delivery_estimate: DeliveryEstimateSchema.nullable().optional(),
});

export const ReviewSchema = obj({
  id: z.string(),
  author_name: z.string().nullable().optional(),
  rating: z.number(),
  title: z.string().nullable().optional(),
  body: z.string().nullable().optional(),
  verified_purchase: z.boolean().optional(),
  created_at: z.string().optional(),
});

export const ProductDetailSchema = ProductCardSchema.extend({
  category: obj({
    id: z.string(),
    slug: z.string(),
    name: z.string(),
    breadcrumb: z.array(obj({ slug: z.string(), name: z.string() })).optional(),
  }),
  short_description: z.string().optional(),
  description: z.string(),
  seo: obj({ title: z.string().optional(), description: z.string().optional() }).optional(),
  specifications: z.array(
    obj({ code: z.string().optional(), label: z.string(), value: z.string() }),
  ),
  variants: z.array(VariantSchema),
  delivery_estimate: DeliveryEstimateSchema.nullable().optional(),
  reviews: obj({ count: z.number(), average: z.number().nullable(), items: z.array(ReviewSchema) }),
  related: z.array(ProductCardSchema),
});

export const pageOf = <T extends z.ZodTypeAny>(item: T) =>
  obj({
    count: z.number(),
    page: z.number(),
    page_size: z.number(),
    next: z.string().nullable(),
    previous: z.string().nullable(),
    results: z.array(item),
  });

export const CategorySchema = obj({
  id: z.string(),
  slug: z.string(),
  name: z.string(),
  parent: z.string().nullable().optional(),
  depth: z.number().optional(),
  image_url: z.string().nullable().optional(),
  description: z.string().nullable().optional(),
  product_count: z.number().optional(),
});
// GET /categories wraps its rows as {count, results} only (no page/next/previous like the other list endpoints).
export const CategoryListSchema = obj({ count: z.number(), results: z.array(CategorySchema) });
export const BrandSchema = obj({
  id: z.string(),
  slug: z.string(),
  name: z.string(),
  logo_url: z.string().nullable().optional(),
  product_count: z.number().optional(),
});

export const HomepageSchema = obj({
  language: z.string(),
  currency: z.string(),
  categories: z.array(CategorySchema),
  brands: z.array(BrandSchema),
  sources: z.array(SourceSchema.extend({ product_count: z.number().optional() })),
  trending: z.array(ProductCardSchema),
  new_arrivals: z.array(ProductCardSchema),
});

export const FiltersSchema = obj({
  categories: z.array(
    obj({ id: z.string(), slug: z.string(), name: z.string(), count: z.number() }),
  ),
  brands: z.array(obj({ id: z.string(), slug: z.string(), name: z.string(), count: z.number() })),
  sources: z.array(SourceSchema.extend({ count: z.number() })),
  sizes: z.array(obj({ code: z.string(), name: z.string(), count: z.number() })),
  colors: z.array(
    obj({
      code: z.string(),
      name: z.string(),
      value: z.string().nullable().optional(),
      count: z.number(),
    }),
  ),
  price_range: obj({
    currency: z.string(),
    min: z.string().nullable(),
    max: z.string().nullable(),
  }),
  flags: obj({
    on_sale: z.number(),
    available: z.number(),
    is_new: z.number(),
    total: z.number(),
  }).optional(),
});

// ---- cart / wishlist ------------------------------------------------------------------------------------------
const NoticeSchema = z.union([
  z.string(),
  obj({ code: z.string(), message: z.string().optional() }),
]);
export const CartItemSchema = obj({
  line_id: z.string(),
  variant_id: z.string(),
  sku: z.string(),
  product: obj({
    id: z.string(),
    slug: z.string(),
    name: z.string(),
    brand: z.string(),
    image: z.string().nullable(),
  }),
  size: obj({ code: z.string(), name: z.string() }).nullable(),
  color: obj({
    code: z.string(),
    name: z.string(),
    swatch: z.string().nullable().optional(),
  }).nullable(),
  quantity: z.number(),
  fulfillment: z.string(),
  fulfillment_type: z.string(),
  source: z.string(),
  available: z.boolean(),
  issues: z.array(NoticeSchema),
  unit_price: MoneySchema,
  list_unit_price: MoneySchema,
  line_total: MoneySchema,
  discount_percent: z.number(),
});
export const CartSchema = obj({
  id: z.string(),
  version: z.number(),
  currency: z.string(),
  items: z.array(CartItemSchema),
  item_count: z.number(),
  totals: obj({
    subtotal: MoneySchema,
    list_total: MoneySchema,
    discount: MoneySchema,
    shipping_estimate: obj({
      method: z.string(),
      amount: MoneySchema,
      is_free: z.boolean(),
      status: z.string(),
    }).nullable(),
    total: MoneySchema,
    total_is_partial: z.boolean(),
  }),
  price_basis: z.string().optional(),
  checkout_ready: z.boolean().optional(),
  warnings: z.array(NoticeSchema).optional(),
  guest_token: z.string().optional(),
});
export const CartValidationSchema = obj({
  valid: z.boolean(),
  issues: z.array(z.unknown()),
  version: z.number().optional(),
});
export const WishlistPutSchema = obj({ product_id: z.string(), in_wishlist: z.boolean() });

// ---- account --------------------------------------------------------------------------------------------------
export const UserSchema = obj({
  id: z.string(),
  email: z.string().nullable(),
  phone: z.string().nullable(),
  first_name: z.string(),
  last_name: z.string(),
  full_name: z.string().optional(),
  status: z.string(),
  email_verified: z.boolean(),
  phone_verified: z.boolean(),
  roles: z.array(z.unknown()).optional(),
  permissions: z.array(z.unknown()).optional(),
  created_at: z.string().optional(),
  last_login: z.string().nullable().optional(),
  profile: obj({
    avatar_url: z.string().nullable(),
    birth_date: z.string().nullable(),
    language: z.string(),
    currency: z.string(),
  }),
});
export const AuthResultSchema = obj({ user: UserSchema, csrf_token: z.string() });
export const AddressSchema = obj({
  id: z.string(),
  label: z.string().optional(),
  recipient_name: z.string(),
  phone: z.string(),
  country: z.string(),
  province: z.string().optional(),
  city: z.string(),
  district: z.string().optional(),
  address_line1: z.string(),
  address_line2: z.string().optional(),
  postal_code: z.string(),
  delivery_instructions: z.string().optional(),
  is_default: z.boolean(),
});

// ---- checkout / orders ----------------------------------------------------------------------------------------
export const ShippingMethodsSchema = obj({
  currency: z.string(),
  supported: z.boolean(),
  methods: z.array(
    obj({
      code: z.string(),
      label: z.string(),
      kind: z.string().optional(),
      description: z.string().optional(),
      fee: MoneySchema,
      is_free: z.boolean(),
      fee_status: z.string().optional(),
      delivery: obj({
        status: z.string().optional(),
        min_days: z.number().nullable().optional(),
        max_days: z.number().nullable().optional(),
        unit: z.string().optional(),
      }).optional(),
    }),
  ),
  disclaimers: z.array(z.string()).optional(),
});
export const CheckoutSchema = obj({
  preview: z.boolean(),
  currency: z.string(),
  lines: z.array(
    obj({
      variant_id: z.string(),
      name: z.string(),
      quantity: z.number(),
      unit_price: MoneySchema,
      line_total: MoneySchema,
      fulfillment_type: z.string(),
    }),
  ),
  shipping: obj({ method: z.string(), label: z.string(), amount: MoneySchema, status: z.string() }),
  totals: obj({
    merchandise: MoneySchema,
    shipping: MoneySchema,
    total: MoneySchema,
    customs_estimate: MoneySchema.optional(),
    separate_charges: MoneySchema.optional(),
    discount_included: MoneySchema.optional(),
    total_irr: z.string().optional(),
  }),
  has_estimated_costs: z.boolean(),
  warnings: z.array(z.string()),
  id: z.string().optional(),
  status: z.string().optional(),
  expires_at: z.string().optional(),
  quote_id: z.string().optional(),
});
export const OrderSummarySchema = obj({
  id: z.string(),
  code: z.string(),
  order_type: z.string(),
  status: z.string(),
  status_label: z.string(),
  placed_at: z.string(),
  item_count: z.number(),
  total: MoneySchema,
  currency: z.string(),
});
export const OrderItemSchema = obj({
  id: z.string(),
  product_name: z.string(),
  brand: z.string().nullable().optional(),
  sku: z.string().optional(),
  size: obj({ code: z.string(), name: z.string() }).nullable().optional(),
  color: obj({ code: z.string(), name: z.string() }).nullable().optional(),
  image: z.string().nullable().optional(),
  quantity: z.number(),
  fulfillment_type: z.string(),
  source: z.string().optional(),
  unit_price: MoneySchema,
  line_total: MoneySchema,
  expected_delivery: obj({
    min_days: z.number().nullable(),
    max_days: z.number().nullable(),
    unit: z.string().optional(),
  })
    .nullable()
    .optional(),
});
export const OrderDetailSchema = OrderSummarySchema.extend({
  checkout_id: z.string().optional(),
  items: z.array(OrderItemSchema),
  shipping_address: obj({
    recipient_name: z.string(),
    city: z.string(),
    address_line1: z.string(),
    postal_code: z.string(),
    phone: z.string().optional(),
  }),
  totals: obj({ items: MoneySchema, shipping: MoneySchema, total: MoneySchema }),
  actions: obj({
    can_cancel: z.boolean(),
    can_pay: z.boolean().optional(),
    can_request_refund: z.boolean().optional(),
  }),
});
export const OrderCreatedSchema = obj({
  checkout_id: z.string(),
  orders: z.array(OrderSummarySchema),
  payment: obj({
    id: z.string(),
    status: z.string(),
    redirect_url: z.string().nullable().optional(),
  }).nullable(),
  payment_error: z.string().nullable().optional(),
});
export const PaymentSchema = obj({
  id: z.string(),
  status: z.string(),
  provider: z.string().optional(),
  redirect_url: z.string().nullable().optional(),
});

// ---- assistant ------------------------------------------------------------------------------------------------
const AIPriceSchema = obj({
  amount: z.string().optional(),
  currency: z.string().optional(),
  status: z.string().optional(),
});
export const AIProductSchema = obj({
  ref: obj({ source: z.string(), id: z.string() }),
  kind: z.string(),
  source: obj({ code: z.string(), name: z.string() }),
  title: z.string(),
  brand: z.string().nullable().optional(),
  product_url: z.string().url().nullable().optional(),
  description: z.string().nullable().optional(),
  prices: obj({
    original: AIPriceSchema.nullable().optional(),
    estimated_maral: AIPriceSchema.nullable().optional(),
    confirmed: z.unknown().optional(),
  }),
  availability: obj({ status: z.string() }).passthrough(),
  images: z.array(ImageSchema).optional(),
  maral: obj({ slug: z.string().nullable(), purchasable_in_cart: z.boolean() }),
  match: obj({ matched: z.array(z.string()), unmet: z.array(z.string()) })
    .partial()
    .optional(),
});
export const AIChatSchema = obj({
  conversation_id: z.string(),
  language: z.string(),
  intent: z.string(),
  assistant_message: z.string(),
  products: z.array(AIProductSchema),
  clarification: obj({
    reason: z.string(),
    question: z.string(),
    options: z.array(z.string()).optional(),
  })
    .nullable()
    .optional(),
  comparison: z.unknown().optional(),
  provider_status: z.array(obj({ source: z.string(), status: z.string() })).optional(),
  relaxed_filters: z.array(z.unknown()).optional(),
  demo_mode: z.boolean(),
  ai_fallback: z.boolean().optional(),
});
export const AIConversationSchema = obj({
  id: z.string(),
  title: z.string().nullable().optional(),
  language: z.string().optional(),
  updated_at: z.string().optional(),
  messages: z.array(
    obj({
      id: z.number().or(z.string()),
      role: z.enum(["user", "assistant"]),
      content: z.string(),
      data: z.unknown().optional(),
    }),
  ),
});
export const AIConversationListSchema = obj({
  results: z.array(
    obj({
      id: z.string(),
      title: z.string().nullable().optional(),
      updated_at: z.string().optional(),
      message_count: z.number().optional(),
    }),
  ),
});
export const AICompareSchema = obj({
  products: z.array(z.unknown()),
  comparison: z.unknown(),
  demo_mode: z.boolean().optional(),
});
