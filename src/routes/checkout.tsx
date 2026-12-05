import { useQuery, useQueryClient } from "@tanstack/react-query";
import { createFileRoute, Link } from "@tanstack/react-router";
import { Check } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { faDigits, toman } from "@/lib/shop-data";
import { useShop } from "@/lib/shop-store";
import { useAuth } from "@/lib/auth";
import { commerce, toLatinDigits } from "@/lib/data/commerce";
import { DATA_MODE } from "@/lib/api/env";
import { ApiError, errorText, fieldError, isApiError } from "@/lib/api/errors";
import type { ApiAddress, ApiOrderCreated } from "@/lib/api/types";
import { Row } from "@/components/shop/CartDrawer";
import { AuthPanel } from "@/components/shop/AuthPanel";
import { ErrorState } from "@/components/shop/States";
import { Skeleton } from "@/components/ui/skeleton";
import { cn } from "@/lib/utils";

export const Route = createFileRoute("/checkout")({
  head: () => ({
    meta: [
      { title: "تسویه حساب — MaralOnlineShop" },
      { name: "description", content: "تکمیل سفارش و پرداخت در مارال." },
      { property: "og:title", content: "تسویه حساب مارال" },
      { property: "og:description", content: "آدرس، روش ارسال، قیمت قطعی و پرداخت." },
    ],
  }),
  component: Checkout,
});

const demo = DATA_MODE === "demo";
const steps = [
  "اطلاعات مشتری",
  "آدرس ارسال",
  "روش ارسال",
  "خلاصه سفارش",
  demo ? "پرداخت آزمایشی" : "پرداخت",
];
type F = Record<string, string | undefined>;
const WARNINGS: Record<string, string> = {
  shipping_fee_estimated: "هزینه ارسال تخمینی است و ممکن است پس از ثبت سفارش تغییر کند.",
  taxes_not_modeled: "مالیات و عوارض احتمالی در این مبلغ لحاظ نشده است.",
};
const safeRedirect = (u: string) => {
  try {
    const x = new URL(u);
    return x.protocol === "https:" || x.protocol === "http:" ? x.toString() : null;
  } catch {
    return null;
  }
};

function Checkout() {
  const auth = useAuth();
  const qc = useQueryClient();
  const { cart, totals, cartStatus, cartError, refreshCart, cartConsumed } = useShop();
  const [step, setStep] = useState(0);
  const [f, setF] = useState<F>({});
  const [errs, setErrs] = useState<F>({});
  const [addrId, setAddrId] = useState<string | null>(null);
  const [newAddr, setNewAddr] = useState(false);
  const [busy, setBusy] = useState(false);
  const [stepError, setStepError] = useState<unknown>(null);
  const [done, setDone] = useState<ApiOrderCreated | null>(null);
  const idemKey = useRef<{ checkout: string; key: string } | null>(null);
  const userId = auth.user?.id ?? null;
  const set = (k: string) => (e: React.ChangeEvent<HTMLInputElement | HTMLTextAreaElement>) =>
    setF({ ...f, [k]: e.target.value });

  useEffect(() => {
    // contact details default to the account's
    if (auth.user)
      setF((x) => ({
        name: auth.user!.full_name || `${auth.user!.first_name} ${auth.user!.last_name}`.trim(),
        phone: auth.user!.phone ?? "",
        ...x,
      }));
  }, [auth.user]);

  const signedIn = auth.status === "authenticated";
  const addressesQ = useQuery({
    queryKey: ["checkout", "addresses", userId],
    enabled: signedIn,
    queryFn: async () => (await commerce()).addresses(),
  });
  const addresses = useMemo(() => addressesQ.data ?? [], [addressesQ.data]);
  const showForm = newAddr || (addressesQ.isSuccess && addresses.length === 0);
  const selected: ApiAddress | undefined = addresses.find((a) => a.id === addrId);
  useEffect(() => {
    if (!addrId && addresses.length)
      setAddrId((addresses.find((a) => a.is_default) ?? addresses[0])!.id);
  }, [addresses, addrId]);

  const methodsQ = useQuery({
    queryKey: [
      "checkout",
      "methods",
      selected?.country,
      selected?.city,
      cart.map((l) => `${l.lineId}:${l.quantity}`).join(","),
    ],
    enabled: signedIn && !done && step >= 2 && !!selected,
    queryFn: async ({ signal }) =>
      (await commerce()).shippingMethods(
        { country: selected!.country, city: selected!.city },
        { signal },
      ),
  });
  const methods = methodsQ.data?.methods ?? [];
  useEffect(() => {
    if (methods.length && !methods.some((m) => m.code === f["ship"]))
      setF((x) => ({ ...x, ship: methods[0]!.code }));
  }, [methods]); // eslint-disable-line react-hooks/exhaustive-deps
  const ship = methods.find((m) => m.code === f["ship"]);

  const previewQ = useQuery({
    queryKey: [
      "checkout",
      "preview",
      addrId,
      f["ship"],
      cart.map((l) => `${l.lineId}:${l.quantity}`).join(","),
    ],
    enabled: signedIn && !done && step >= 3 && !!addrId && !!f["ship"] && !!ship,
    queryFn: async ({ signal }) =>
      (await commerce()).preview(
        { address_id: addrId!, shipping_method: f["ship"]!, currency: "IRT" },
        { signal },
      ),
  });
  const preview = previewQ.data;

  const validate = () => {
    const e: F = {};
    if (step === 0) {
      if ((f["name"] ?? "").trim().length < 3) e["name"] = "نام و نام خانوادگی را کامل وارد کنید.";
      if (!/^(09|۰۹)[0-9۰-۹]{9}$/.test(f["phone"] ?? ""))
        e["phone"] = "شماره موبایل معتبر نیست (مثال: ۰۹۱۲۳۴۵۶۷۸۹).";
    }
    if (step === 1 && showForm) {
      if (!f["city"]?.trim()) e["city"] = "شهر را وارد کنید.";
      if ((f["addr"] ?? "").trim().length < 10) e["addr"] = "آدرس کامل را وارد کنید.";
      if (!/^[0-9۰-۹]{10}$/.test(f["zip"] ?? "")) e["zip"] = "کد پستی ۱۰ رقمی است.";
    }
    setErrs(e);
    return Object.keys(e).length === 0;
  };

  const saveAddress = async () => {
    const c = await commerce();
    try {
      const a = await c.addAddress({
        recipient_name: f["name"]!.trim(),
        phone: toLatinDigits(f["phone"]!),
        country: "IR",
        city: f["city"]!.trim(),
        address_line1: f["addr"]!.trim(),
        postal_code: toLatinDigits(f["zip"]!),
        ...(f["province"]?.trim() && { province: f["province"].trim() }),
      });
      await qc.invalidateQueries({ queryKey: ["checkout", "addresses"] });
      setAddrId(a.id);
      setNewAddr(false);
      return true;
    } catch (e) {
      const map: F = {}; // server field names -> our input keys
      for (const [srv, local] of [
        ["recipient_name", "name"],
        ["phone", "phone"],
        ["city", "city"],
        ["address_line1", "addr"],
        ["postal_code", "zip"],
      ] as const) {
        const m = fieldError(e, srv);
        if (m) map[local] = m;
      }
      if (Object.keys(map).length) {
        setErrs(map);
        if (map["name"] || map["phone"]) setStep(0);
      } else setStepError(e);
      return false;
    }
  };

  const placeOrder = async () => {
    setBusy(true);
    setStepError(null);
    try {
      const c = await commerce();
      const co = await c.create({
        address_id: addrId!,
        shipping_method: f["ship"]!,
        currency: "IRT",
      });
      if (!co.id) throw new Error("checkout id missing");
      if (idemKey.current?.checkout !== co.id)
        idemKey.current = { checkout: co.id, key: crypto.randomUUID() };
      const r = await c.placeOrder(
        {
          checkout_id: co.id,
          ...(co.totals.total_irr && { accepted_total_irr: co.totals.total_irr }),
        },
        idemKey.current.key,
      );
      cartConsumed();
      const url = r.payment?.redirect_url ? safeRedirect(r.payment.redirect_url) : null;
      if (url) {
        window.location.assign(url);
        return;
      }
      setDone(r);
    } catch (e) {
      setStepError(e);
    } finally {
      setBusy(false);
    }
  };

  const next = async () => {
    if (!validate()) return;
    if (step === 1 && showForm) {
      setBusy(true);
      const ok = await saveAddress();
      setBusy(false);
      if (!ok) return;
    }
    if (step === 1 && !addrId && !showForm) return;
    if (step === 4) {
      await placeOrder();
      return;
    }
    setStepError(null);
    setStep(step + 1);
  };

  const lineImage = useMemo(() => new Map(cart.map((l) => [l.variantId, l.image])), [cart]);
  // The checkout payload carries the catalogue-language name; the cart has the localized one for the active language.
  const lineName = useMemo(() => new Map(cart.map((l) => [l.variantId, l.name])), [cart]);

  if (done) {
    const first = done.orders[0];
    return (
      <div className="mx-auto max-w-lg px-6 py-24 text-center animate-rise">
        <span className="mx-auto grid size-20 place-items-center rounded-full bg-success/15 text-success">
          <Check className="size-9" />
        </span>
        <h1 className="mt-6 text-3xl font-semibold">سفارش شما ثبت شد</h1>
        <p className="mt-3 text-muted-foreground">
          کد پیگیری:{" "}
          {done.orders.map((o) => (
            <span key={o.id} dir="ltr" className="mx-1 font-mono text-foreground">
              {o.code}
            </span>
          ))}
        </p>
        {demo ? (
          <p className="mt-2 text-xs text-muted-foreground">
            این یک سفارش آزمایشی است و هیچ پرداختی انجام نشده.
          </p>
        ) : done.payment_error ? (
          <p role="status" className="mt-4 rounded-2xl bg-accent/10 p-4 text-sm">
            سفارش ثبت شد و در انتظار پرداخت است، اما شروع پرداخت آنلاین در حال حاضر ممکن نیست. از
            بخش «سفارش‌ها» در حساب کاربری می‌توانید پرداخت را دوباره انجام دهید.
          </p>
        ) : (
          <p className="mt-2 text-sm text-muted-foreground">وضعیت: {first?.status_label}</p>
        )}
        <div className="mt-8 flex justify-center gap-3">
          <Link to="/account" className="rounded-full border px-8 py-3.5">
            سفارش‌های من
          </Link>
          <Link to="/shop" className="rounded-full bg-primary px-8 py-3.5 text-primary-foreground">
            ادامه خرید
          </Link>
        </div>
      </div>
    );
  }

  const wrap = (c: React.ReactNode) => (
    <div className="mx-auto max-w-6xl px-4 pt-10 md:px-6">
      <h1 className="mb-8 text-3xl font-semibold">تسویه حساب</h1>
      {c}
    </div>
  );
  if (auth.status === "loading")
    return wrap(
      <div className="space-y-4" role="status" aria-label="در حال بارگذاری">
        <Skeleton className="h-10 w-full rounded-full" />
        <Skeleton className="h-64 w-full rounded-3xl" />
      </div>,
    );
  if (auth.status === "error") return wrap(<ErrorState error={auth.error} onRetry={auth.retry} />);
  if (!auth.configured)
    return wrap(
      <ErrorState error={new ApiError({ kind: "unconfigured" })} title="سرور تنظیم نشده است" />,
    );
  if (cartStatus === "loading" && cart.length === 0 && auth.status === "authenticated")
    return wrap(<Skeleton className="h-64 w-full rounded-3xl" />);
  if (cartStatus === "error" && cart.length === 0)
    return wrap(<ErrorState error={cartError} onRetry={refreshCart} />);
  if (auth.status === "anonymous")
    return wrap(
      <AuthPanel reason="برای ثبت سفارش وارد حساب کاربری شوید یا ثبت‌نام کنید. سبد خرید شما حفظ می‌شود." />,
    );
  if (!cart.length)
    return (
      <div className="py-32 text-center text-muted-foreground">
        سبد خرید خالی است.{" "}
        <Link to="/shop" className="text-foreground underline">
          رفتن به فروشگاه
        </Link>
      </div>
    );

  const field = (
    k: string,
    label: string,
    opts: { dir?: "ltr"; area?: boolean; disabled?: boolean } = {},
  ) => (
    <label className="block space-y-1.5 text-sm">
      <span>{label}</span>
      {opts.area ? (
        <textarea
          value={f[k] ?? ""}
          onChange={set(k)}
          rows={3}
          className={cn(
            "w-full rounded-2xl border bg-card px-4 py-3 outline-none focus:ring-2 focus:ring-ring",
            errs[k] && "border-destructive",
          )}
        />
      ) : (
        <input
          value={f[k] ?? ""}
          onChange={set(k)}
          dir={opts.dir}
          disabled={opts.disabled}
          className={cn(
            "w-full rounded-full border bg-card px-4 py-3 outline-none focus:ring-2 focus:ring-ring disabled:opacity-60",
            errs[k] && "border-destructive",
          )}
        />
      )}
      {errs[k] && <span className="text-xs text-destructive">{errs[k]}</span>}
    </label>
  );
  const feeText = (m: {
    fee: { amount: string };
    is_free: boolean;
    fee_status?: string | undefined;
  }) =>
    m.is_free || Number(m.fee.amount) === 0
      ? "رایگان"
      : `${toman(Number(m.fee.amount))}${m.fee_status === "estimated" ? " (تخمینی)" : ""}`;
  const sidebarShip = preview
    ? Number(preview.totals.shipping.amount)
    : ship
      ? Number(ship.fee.amount)
      : totals.shipping;
  const customs = preview?.totals.customs_estimate
    ? Number(preview.totals.customs_estimate.amount)
    : 0;
  const payable = preview ? Number(preview.totals.total.amount) : totals.subtotal + sidebarShip;

  return (
    <div className="mx-auto max-w-6xl px-4 pt-10 md:px-6">
      <h1 className="text-3xl font-semibold">تسویه حساب</h1>
      <ol className="no-scrollbar mt-8 flex gap-2 overflow-x-auto">
        {steps.map((s, i) => (
          <li
            key={s}
            className={cn(
              "flex shrink-0 items-center gap-2 rounded-full px-4 py-2 text-xs",
              i === step
                ? "bg-primary text-primary-foreground"
                : i < step
                  ? "bg-champagne"
                  : "bg-muted text-muted-foreground",
            )}
          >
            <span className="grid size-5 place-items-center rounded-full bg-background/20">
              {i < step ? <Check className="size-3" /> : faDigits(i + 1)}
            </span>
            {s}
          </li>
        ))}
      </ol>
      <div className="mt-8 grid gap-8 lg:grid-cols-[1fr_360px]">
        <div className="space-y-4 rounded-3xl bg-card/60 p-6 md:p-8">
          {step === 0 && (
            <>
              {field("name", "نام و نام خانوادگی")}
              {field("phone", "شماره موبایل", { dir: "ltr" })}
              <label className="block space-y-1.5 text-sm">
                <span>ایمیل</span>
                <input
                  value={auth.user?.email ?? ""}
                  disabled
                  dir="ltr"
                  className="w-full rounded-full border bg-card px-4 py-3 opacity-60"
                />
              </label>
            </>
          )}
          {step === 1 && (
            <>
              {addressesQ.isPending && <Skeleton className="h-24 w-full rounded-2xl" />}
              {addressesQ.isError && (
                <ErrorState
                  compact
                  error={addressesQ.error}
                  onRetry={() => void addressesQ.refetch()}
                />
              )}
              {!showForm &&
                addresses.map((a) => (
                  <button
                    key={a.id}
                    onClick={() => setAddrId(a.id)}
                    className={cn(
                      "block w-full rounded-2xl border p-5 text-start text-sm",
                      addrId === a.id && "border-foreground bg-background",
                    )}
                  >
                    <span className="font-medium" dir="auto">
                      {a.label || a.recipient_name}
                    </span>
                    <span className="mt-1 block text-muted-foreground" dir="auto">
                      {a.city}، {a.address_line1} — {faDigits(a.postal_code)}
                    </span>
                  </button>
                ))}
              {!showForm && addressesQ.isSuccess && (
                <button
                  onClick={() => {
                    setNewAddr(true);
                    setErrs({});
                  }}
                  className="text-sm underline underline-offset-4"
                >
                  افزودن آدرس جدید
                </button>
              )}
              {showForm && (
                <>
                  {field("city", "شهر")}
                  {field("addr", "آدرس کامل", { area: true })}
                  {field("zip", "کد پستی", { dir: "ltr" })}
                  {newAddr && addresses.length > 0 && (
                    <button
                      onClick={() => setNewAddr(false)}
                      className="text-sm underline underline-offset-4"
                    >
                      استفاده از آدرس‌های ذخیره‌شده
                    </button>
                  )}
                </>
              )}
            </>
          )}
          {step === 2 && (
            <>
              {methodsQ.isPending &&
                Array.from({ length: 2 }, (_, i) => (
                  <Skeleton key={i} className="h-16 w-full rounded-2xl" />
                ))}
              {methodsQ.isError && (
                <ErrorState
                  compact
                  error={methodsQ.error}
                  onRetry={() => void methodsQ.refetch()}
                />
              )}
              {methodsQ.isSuccess && !methodsQ.data.supported && (
                <p role="alert" className="text-sm text-destructive">
                  ارسال به این مقصد در حال حاضر پشتیبانی نمی‌شود. آدرس دیگری انتخاب کنید.
                </p>
              )}
              {methods.map((o) => (
                <button
                  key={o.code}
                  onClick={() => setF({ ...f, ship: o.code })}
                  className={cn(
                    "flex w-full justify-between rounded-2xl border p-5 text-start",
                    f["ship"] === o.code && "border-foreground bg-background",
                  )}
                >
                  <span dir="auto">{o.label}</span>
                  <span className="text-muted-foreground">{feeText(o)}</span>
                </button>
              ))}
            </>
          )}
          {step === 3 && (
            <div className="space-y-3">
              {previewQ.isPending &&
                Array.from({ length: 2 }, (_, i) => (
                  <Skeleton key={i} className="h-16 w-full rounded-2xl" />
                ))}
              {previewQ.isError && (
                <ErrorState
                  compact
                  error={previewQ.error}
                  onRetry={() => void previewQ.refetch()}
                  title="محاسبه‌ی قیمت انجام نشد"
                />
              )}
              {preview && (
                <>
                  {preview.lines.map((l) => {
                    const img = lineImage.get(l.variant_id);
                    return (
                      <div key={l.variant_id} className="flex items-center gap-3 text-sm">
                        {img ? (
                          <img src={img} alt="" className="h-16 w-12 rounded-lg object-cover" />
                        ) : (
                          <div className="h-16 w-12 rounded-lg bg-muted" />
                        )}
                        <span className="flex-1" dir="auto">
                          {lineName.get(l.variant_id) ?? l.name} × {faDigits(l.quantity)}
                        </span>
                        <span>{toman(Number(l.line_total.amount))}</span>
                      </div>
                    );
                  })}
                  <p className="pt-3 text-sm text-muted-foreground" dir="auto">
                    ارسال به: {selected?.city}، {selected?.address_line1}
                  </p>
                  {(preview.has_estimated_costs || preview.warnings.length > 0) && (
                    <ul className="space-y-1 rounded-2xl bg-accent/10 p-4 text-xs">
                      {preview.warnings.map((w) => (
                        <li key={w}>{WARNINGS[w] ?? "برخی هزینه‌ها تخمینی هستند."}</li>
                      ))}
                    </ul>
                  )}
                </>
              )}
            </div>
          )}
          {step === 4 && (
            <div className="space-y-4">
              {demo ? (
                <p className="rounded-2xl bg-accent/10 p-4 text-sm text-accent">
                  این مرحله آزمایشی است. هیچ اطلاعات کارتی دریافت نمی‌شود و پرداخت واقعی انجام
                  نمی‌گیرد.
                </p>
              ) : (
                <p className="rounded-2xl bg-accent/10 p-4 text-sm">
                  با زدن «پرداخت و ثبت سفارش» سفارش شما با مبلغ قطعی <b>{toman(payable)}</b> ثبت
                  می‌شود و برای پرداخت به درگاه امن منتقل می‌شوید. اطلاعات کارتی در مارال دریافت یا
                  نگهداری نمی‌شود.
                </p>
              )}
              {stepError != null && (
                <div
                  role="alert"
                  className="rounded-2xl border border-destructive/40 p-4 text-sm text-destructive"
                >
                  {errorText(stepError)}
                  {isApiError(stepError) && stepError.requestId && (
                    <span className="mt-1 block text-[10px] opacity-70" dir="ltr">
                      ref: {stepError.requestId}
                    </span>
                  )}
                  <button
                    onClick={() => {
                      setStepError(null);
                      void qc.invalidateQueries({ queryKey: ["checkout"] });
                      refreshCart();
                      setStep(3);
                    }}
                    className="mt-2 block underline underline-offset-4"
                  >
                    بازبینی خلاصه‌ی سفارش
                  </button>
                </div>
              )}
            </div>
          )}
          {step !== 4 && stepError != null && (
            <p role="alert" className="text-sm text-destructive">
              {errorText(stepError)}
            </p>
          )}
          <div className="flex justify-between pt-4">
            <button
              disabled={step === 0 || busy}
              onClick={() => {
                setStepError(null);
                setStep(step - 1);
              }}
              className="rounded-full border px-6 py-3 text-sm disabled:opacity-30"
            >
              مرحله قبل
            </button>
            <button
              disabled={
                busy ||
                (step === 2 && (!ship || !methodsQ.data?.supported)) ||
                (step === 3 && !preview) ||
                (step === 1 && !showForm && !addrId)
              }
              onClick={() => void next()}
              className="rounded-full bg-primary px-8 py-3 text-sm text-primary-foreground disabled:opacity-50"
            >
              {busy
                ? "لطفاً صبر کنید…"
                : step === 4
                  ? demo
                    ? "پرداخت آزمایشی"
                    : "پرداخت و ثبت سفارش"
                  : "ادامه"}
            </button>
          </div>
        </div>
        <aside className="glass h-fit space-y-2 rounded-3xl p-6 text-sm">
          <p className="mb-3 font-semibold">خلاصه سفارش</p>
          <Row
            k={`کالاها (${faDigits(totals.count)})`}
            v={toman(preview ? Number(preview.totals.merchandise.amount) : totals.subtotal)}
          />
          <Row
            k={step >= 2 && ship ? "ارسال" : "ارسال (تخمینی)"}
            v={sidebarShip ? toman(sidebarShip) : step >= 2 ? "رایگان" : "در مرحله بعد"}
          />
          {customs > 0 && <Row k="گمرک (تخمینی)" v={toman(customs)} />}
          <Row k={preview ? "مبلغ قابل پرداخت" : "مبلغ تخمینی"} v={toman(payable)} bold />
          {!preview && (
            <p className="pt-2 text-[11px] text-muted-foreground">
              قیمت قطعی در مرحله‌ی «خلاصه سفارش» محاسبه می‌شود و ممکن است با تخمین سبد متفاوت باشد.
            </p>
          )}
        </aside>
      </div>
    </div>
  );
}
