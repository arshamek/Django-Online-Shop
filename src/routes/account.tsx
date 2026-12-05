import { useQuery, useQueryClient } from "@tanstack/react-query";
import { createFileRoute, Link } from "@tanstack/react-router";
import { Globe, Heart, LogOut, MapPin, Package, User } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { useShop, type Lang } from "@/lib/shop-store";
import { useAuth } from "@/lib/auth";
import { account } from "@/lib/api/endpoints";
import { ApiError, errorText, fieldError } from "@/lib/api/errors";
import { API_ORIGIN } from "@/lib/api/env";
import { commerce, toLatinDigits } from "@/lib/data/commerce";
import { deliveryText, faDigits, formatDate, toman } from "@/lib/shop-data";
import { AuthPanel } from "@/components/shop/AuthPanel";
import { EmptyState, ErrorState } from "@/components/shop/States";
import { Skeleton } from "@/components/ui/skeleton";
import { WishlistGrid } from "./wishlist";
import { cn } from "@/lib/utils";

export const Route = createFileRoute("/account")({
  head: () => ({
    meta: [
      { title: "حساب کاربری — MaralOnlineShop" },
      { name: "description", content: "پروفایل، سفارش‌ها و آدرس‌های شما در مارال." },
      { property: "og:title", content: "حساب کاربری مارال" },
      { property: "og:description", content: "مدیریت سفارش‌ها و اطلاعات حساب." },
    ],
  }),
  component: Account,
});

const tabs = [
  { k: "profile", l: "اطلاعات حساب", i: User },
  { k: "orders", l: "سفارش‌ها", i: Package },
  { k: "addr", l: "آدرس‌ها", i: MapPin },
  { k: "wish", l: "علاقه‌مندی‌ها", i: Heart },
  { k: "lang", l: "زبان", i: Globe },
] as const;
const input =
  "w-full rounded-full border bg-card px-4 py-3 outline-none focus:ring-2 focus:ring-ring";
const safeRedirect = (u: string) => {
  try {
    const x = new URL(u);
    return x.protocol === "https:" || x.protocol === "http:" ? x.toString() : null;
  } catch {
    return null;
  }
};

function Account() {
  const auth = useAuth();
  const [tab, setTab] = useState<(typeof tabs)[number]["k"]>("profile");
  const { lang, setLang } = useShop();

  if (auth.status === "loading")
    return (
      <div
        className="mx-auto max-w-7xl space-y-4 px-4 pt-10 md:px-6"
        role="status"
        aria-label="در حال بارگذاری"
      >
        <Skeleton className="h-16 w-64" />
        <Skeleton className="h-64 w-full rounded-3xl" />
      </div>
    );
  if (auth.status === "error")
    return (
      <div className="mx-auto max-w-7xl px-4 pt-10 md:px-6">
        <ErrorState error={auth.error} onRetry={auth.retry} />
      </div>
    );
  if (!auth.configured)
    return (
      <div className="mx-auto max-w-7xl px-4 pt-10 md:px-6">
        <ErrorState error={new ApiError({ kind: "unconfigured" })} title="سرور تنظیم نشده است" />
      </div>
    );
  if (auth.status === "anonymous" || !auth.user)
    return (
      <div className="mx-auto max-w-7xl px-4 pt-10 md:px-6">
        <h1 className="mb-8 text-center text-3xl font-semibold">حساب کاربری</h1>
        <AuthPanel reason="برای دیدن سفارش‌ها، آدرس‌ها و علاقه‌مندی‌ها وارد شوید." />
      </div>
    );

  const u = auth.user;
  const name = u.full_name || `${u.first_name} ${u.last_name}`.trim() || u.email || "";
  return (
    <div className="mx-auto max-w-7xl px-4 pt-10 md:px-6">
      <div className="flex items-center gap-4">
        <span
          className="grid size-16 place-items-center rounded-full bg-champagne font-display text-2xl"
          aria-hidden
        >
          {[...name][0] ?? "؟"}
        </span>
        <div>
          <h1 className="text-2xl font-semibold" dir="auto">
            {name}
          </h1>
          <p className="text-sm text-muted-foreground" dir="auto">
            {u.email ?? u.phone}
          </p>
        </div>
      </div>
      <div className="mt-10 grid gap-8 md:grid-cols-[220px_1fr]">
        <nav className="no-scrollbar flex gap-2 overflow-x-auto md:flex-col">
          {tabs.map(({ k, l, i: I }) => (
            <button
              key={k}
              onClick={() => setTab(k)}
              className={cn(
                "flex shrink-0 items-center gap-3 rounded-full px-4 py-3 text-sm",
                tab === k ? "bg-primary text-primary-foreground" : "hover:bg-muted",
              )}
            >
              <I className="size-4" />
              {l}
            </button>
          ))}
          <button
            onClick={() => void auth.logout()}
            className="flex shrink-0 items-center gap-3 rounded-full px-4 py-3 text-sm text-destructive hover:bg-destructive/10"
          >
            <LogOut className="size-4" />
            خروج
          </button>
        </nav>
        <div className="rounded-3xl bg-card/60 p-6 md:p-8">
          {tab === "profile" && <Profile />}
          {tab === "orders" && <Orders />}
          {tab === "addr" && <Addresses />}
          {tab === "wish" && <WishlistGrid />}
          {tab === "lang" && (
            <div className="flex flex-wrap gap-2">
              {(
                [
                  ["fa", "فارسی"],
                  ["en", "English"],
                  ["ar", "العربية"],
                  ["tr", "Türkçe"],
                ] as [Lang, string][]
              ).map(([k, l]) => (
                <button
                  key={k}
                  onClick={() => setLang(k)}
                  className={cn(
                    "rounded-full border px-5 py-2.5 text-sm",
                    lang === k && "border-foreground bg-foreground text-background",
                  )}
                >
                  {l}
                </button>
              ))}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}

function Profile() {
  const { user, updateUser } = useAuth();
  const [edit, setEdit] = useState(false);
  const [f, setF] = useState({
    first_name: user?.first_name ?? "",
    last_name: user?.last_name ?? "",
  });
  const [err, setErr] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);
  if (!user) return null;
  const save = async () => {
    setBusy(true);
    setErr(null);
    try {
      updateUser(
        await account.update({ first_name: f.first_name.trim(), last_name: f.last_name.trim() }),
      );
      setEdit(false);
      toast.success("اطلاعات ذخیره شد.");
    } catch (e) {
      setErr(e);
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="space-y-4">
      <dl className="grid gap-4 text-sm sm:grid-cols-2">
        {edit ? (
          <>
            {(["first_name", "last_name"] as const).map((k) => (
              <label key={k} className="block space-y-1.5 text-sm">
                <span>{k === "first_name" ? "نام" : "نام خانوادگی"}</span>
                <input
                  value={f[k]}
                  onChange={(e) => setF({ ...f, [k]: e.target.value })}
                  className={cn(input, fieldError(err, k) && "border-destructive")}
                />
                {fieldError(err, k) && (
                  <span className="text-xs text-destructive">{fieldError(err, k)}</span>
                )}
              </label>
            ))}
          </>
        ) : (
          <div className="rounded-2xl bg-background p-4">
            <dt className="text-muted-foreground">نام</dt>
            <dd className="mt-1" dir="auto">
              {user.full_name || "—"}
            </dd>
          </div>
        )}
        {[
          ["موبایل", user.phone ? faDigits(user.phone) : "—"],
          ["ایمیل", user.email ?? "—"],
          ...(user.profile.birth_date ? [["تاریخ تولد", formatDate(user.profile.birth_date)]] : []),
          ...(user.created_at ? [["تاریخ عضویت", formatDate(user.created_at)]] : []),
        ].map(([a, b]) => (
          <div key={a} className="rounded-2xl bg-background p-4">
            <dt className="text-muted-foreground">{a}</dt>
            <dd className="mt-1" dir="auto">
              {b}
            </dd>
          </div>
        ))}
      </dl>
      {err != null && !fieldError(err, "first_name", "last_name") && (
        <p role="alert" className="text-sm text-destructive">
          {errorText(err)}
        </p>
      )}
      {edit ? (
        <div className="flex gap-2">
          <button
            disabled={busy}
            onClick={() => void save()}
            className="rounded-full bg-primary px-6 py-2.5 text-sm text-primary-foreground disabled:opacity-60"
          >
            {busy ? "در حال ذخیره…" : "ذخیره"}
          </button>
          <button
            onClick={() => setEdit(false)}
            className="rounded-full border px-6 py-2.5 text-sm"
          >
            انصراف
          </button>
        </div>
      ) : (
        <button
          onClick={() => setEdit(true)}
          className="rounded-full border px-6 py-2.5 text-sm hover:border-foreground"
        >
          ویرایش نام
        </button>
      )}
    </div>
  );
}

function Orders() {
  const { user } = useAuth();
  const q = useQuery({
    queryKey: ["orders", user?.id],
    queryFn: async ({ signal }) => (await commerce()).orders({ signal }),
  });
  const [open, setOpen] = useState<string | null>(null);
  if (q.isPending)
    return (
      <div className="space-y-3" role="status" aria-label="در حال بارگذاری">
        {Array.from({ length: 3 }, (_, i) => (
          <Skeleton key={i} className="h-14 w-full rounded-2xl" />
        ))}
      </div>
    );
  if (q.isError) return <ErrorState compact error={q.error} onRetry={() => void q.refetch()} />;
  if (!q.data.length)
    return (
      <EmptyState
        title="هنوز سفارشی ثبت نکرده‌اید"
        action={
          <Link
            to="/shop"
            className="rounded-full bg-primary px-8 py-3 text-sm text-primary-foreground"
          >
            شروع خرید
          </Link>
        }
      />
    );
  return (
    <div className="space-y-3">
      {q.data.map((o) => (
        <div key={o.id} className="rounded-2xl bg-background text-sm">
          <button
            onClick={() => setOpen(open === o.code ? null : o.code)}
            aria-expanded={open === o.code}
            className="flex w-full flex-wrap items-center justify-between gap-2 p-4 text-start"
          >
            <span dir="ltr" className="font-mono">
              {o.code}
            </span>
            <span className="text-muted-foreground">{formatDate(o.placed_at)}</span>
            <span className="rounded-full bg-champagne px-3 py-1 text-xs">{o.status_label}</span>
            <span>{toman(Number(o.total.amount))}</span>
          </button>
          {open === o.code && <OrderDetail code={o.code} />}
        </div>
      ))}
    </div>
  );
}

function OrderDetail({ code }: { code: string }) {
  const qc = useQueryClient();
  const q = useQuery({
    queryKey: ["order", code],
    queryFn: async ({ signal }) => (await commerce()).order(code, { signal }),
  });
  const [busy, setBusy] = useState(false);
  if (q.isPending)
    return (
      <div className="space-y-2 border-t p-4">
        <Skeleton className="h-4 w-1/2" />
        <Skeleton className="h-4 w-1/3" />
      </div>
    );
  if (q.isError)
    return (
      <div className="border-t">
        <ErrorState compact error={q.error} onRetry={() => void q.refetch()} />
      </div>
    );
  const o = q.data;
  const pay = async () => {
    if (!o.checkout_id) return;
    setBusy(true);
    try {
      const r = await (await commerce()).pay(o.checkout_id, crypto.randomUUID());
      const url = r.redirect_url ? safeRedirect(r.redirect_url) : null;
      if (url) window.location.assign(url);
      else {
        toast.success("پرداخت آغاز شد.");
        void qc.invalidateQueries({ queryKey: ["order", code] });
      }
    } catch (e) {
      toast.error(errorText(e));
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="space-y-3 border-t p-4">
      {o.items.map((i) => (
        <div key={i.id} className="flex items-center gap-3">
          {i.image ? (
            <img
              src={i.image.startsWith("/") ? new URL(i.image, API_ORIGIN).toString() : i.image}
              alt=""
              className="h-14 w-10 rounded-lg object-cover"
            />
          ) : (
            <div className="h-14 w-10 rounded-lg bg-muted" />
          )}
          <div className="flex-1">
            <p dir="auto">
              {i.product_name} × {faDigits(i.quantity)}
            </p>
            <p className="text-xs text-muted-foreground">
              {[i.size?.name, i.color?.name].filter(Boolean).join(" · ")}
              {deliveryText(
                i.expected_delivery
                  ? {
                      min: i.expected_delivery.min_days,
                      max: i.expected_delivery.max_days,
                      unit: i.expected_delivery.unit ?? "working_days",
                    }
                  : null,
              ) &&
                ` · تحویل ${deliveryText({ min: i.expected_delivery!.min_days, max: i.expected_delivery!.max_days, unit: i.expected_delivery!.unit ?? "working_days" })}`}
            </p>
          </div>
          <span>{toman(Number(i.line_total.amount))}</span>
        </div>
      ))}
      <p className="text-xs text-muted-foreground" dir="auto">
        ارسال به: {o.shipping_address.recipient_name}، {o.shipping_address.city}،{" "}
        {o.shipping_address.address_line1}
      </p>
      <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
        <span className="font-semibold">مجموع: {toman(Number(o.totals.total.amount))}</span>
        {o.actions.can_pay && o.checkout_id && (
          <button
            disabled={busy}
            onClick={() => void pay()}
            className="rounded-full bg-primary px-6 py-2.5 text-xs text-primary-foreground disabled:opacity-60"
          >
            {busy ? "لطفاً صبر کنید…" : "پرداخت سفارش"}
          </button>
        )}
      </div>
    </div>
  );
}

function Addresses() {
  const { user } = useAuth();
  const qc = useQueryClient();
  const q = useQuery({
    queryKey: ["addresses", user?.id],
    queryFn: async ({ signal }) => (await commerce()).addresses({ signal }),
  });
  const [adding, setAdding] = useState(false);
  const [f, setF] = useState<Record<string, string>>({});
  const [err, setErr] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);
  const set = (k: string) => (e: React.ChangeEvent<HTMLInputElement>) =>
    setF({ ...f, [k]: e.target.value });
  const save = async () => {
    setBusy(true);
    setErr(null);
    try {
      await (
        await commerce()
      ).addAddress({
        recipient_name: (f["recipient_name"] ?? "").trim(),
        phone: toLatinDigits(f["phone"] ?? ""),
        country: "IR",
        city: (f["city"] ?? "").trim(),
        address_line1: (f["address_line1"] ?? "").trim(),
        postal_code: toLatinDigits(f["postal_code"] ?? ""),
      });
      await qc.invalidateQueries({ queryKey: ["addresses"] });
      setAdding(false);
      setF({});
    } catch (e) {
      setErr(e);
    } finally {
      setBusy(false);
    }
  };
  const del = async (id: string) => {
    try {
      await (await commerce()).deleteAddress(id);
      await qc.invalidateQueries({ queryKey: ["addresses"] });
    } catch (e) {
      toast.error(errorText(e));
    }
  };
  if (q.isPending) return <Skeleton className="h-24 w-full rounded-2xl" />;
  if (q.isError) return <ErrorState compact error={q.error} onRetry={() => void q.refetch()} />;
  return (
    <div className="space-y-3">
      {q.data.length === 0 && !adding && <EmptyState title="هنوز آدرسی ذخیره نکرده‌اید" />}
      {q.data.map((a) => (
        <div
          key={a.id}
          className="flex items-start justify-between gap-3 rounded-2xl bg-background p-5 text-sm"
        >
          <div>
            <p className="font-medium" dir="auto">
              {a.label || a.recipient_name}
              {a.is_default && (
                <span className="ms-2 text-xs text-muted-foreground">(پیش‌فرض)</span>
              )}
            </p>
            <p className="mt-1 text-muted-foreground" dir="auto">
              {a.city}، {a.address_line1} — کد پستی {faDigits(a.postal_code)}
            </p>
          </div>
          <button
            onClick={() => void del(a.id)}
            className="text-xs text-destructive underline underline-offset-4"
          >
            حذف
          </button>
        </div>
      ))}
      {adding ? (
        <div className="space-y-3 rounded-2xl bg-background p-5">
          {(
            [
              ["recipient_name", "نام گیرنده"],
              ["phone", "موبایل گیرنده"],
              ["city", "شهر"],
              ["address_line1", "آدرس کامل"],
              ["postal_code", "کد پستی"],
            ] as const
          ).map(([k, l]) => (
            <label key={k} className="block space-y-1.5 text-sm">
              <span>{l}</span>
              <input
                value={f[k] ?? ""}
                onChange={set(k)}
                dir={k === "phone" || k === "postal_code" ? "ltr" : undefined}
                className={cn(input, fieldError(err, k) && "border-destructive")}
              />
              {fieldError(err, k) && (
                <span className="text-xs text-destructive">{fieldError(err, k)}</span>
              )}
            </label>
          ))}
          {err != null &&
            !["recipient_name", "phone", "city", "address_line1", "postal_code"].some((k) =>
              fieldError(err, k),
            ) && (
              <p role="alert" className="text-sm text-destructive">
                {errorText(err)}
              </p>
            )}
          <div className="flex gap-2">
            <button
              disabled={busy}
              onClick={() => void save()}
              className="rounded-full bg-primary px-6 py-2.5 text-sm text-primary-foreground disabled:opacity-60"
            >
              {busy ? "در حال ذخیره…" : "ذخیره آدرس"}
            </button>
            <button
              onClick={() => {
                setAdding(false);
                setErr(null);
              }}
              className="rounded-full border px-6 py-2.5 text-sm"
            >
              انصراف
            </button>
          </div>
        </div>
      ) : (
        <button
          onClick={() => setAdding(true)}
          className="rounded-full border px-6 py-2.5 text-sm hover:border-foreground"
        >
          افزودن آدرس
        </button>
      )}
    </div>
  );
}
