import { useState } from "react";
import { fieldError, errorText, isApiError } from "@/lib/api/errors";
import { useAuth } from "@/lib/auth";
import { cn } from "@/lib/utils";

const input =
  "w-full rounded-full border bg-card px-4 py-3 outline-none focus:ring-2 focus:ring-ring";

/** Sign in / register, rendered inside the existing /account and /checkout screens (no new routes). */
export function AuthPanel({ reason }: { reason?: string }) {
  const { login, register } = useAuth();
  const [mode, setMode] = useState<"login" | "register">("login");
  const [f, setF] = useState({
    identifier: "",
    password: "",
    first_name: "",
    last_name: "",
    email: "",
    phone: "",
  });
  const [err, setErr] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);
  const set = (k: keyof typeof f) => (e: React.ChangeEvent<HTMLInputElement>) =>
    setF({ ...f, [k]: e.target.value });

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (busy) return;
    setBusy(true);
    setErr(null);
    try {
      if (mode === "login") await login(f.identifier.trim(), f.password);
      else
        await register({
          first_name: f.first_name.trim(),
          last_name: f.last_name.trim(),
          password: f.password,
          ...(f.email.trim() && { email: f.email.trim() }),
          ...(f.phone.trim() && { phone: f.phone.trim() }),
        });
    } catch (e2) {
      setErr(e2);
    } finally {
      setBusy(false);
    }
  };
  const fe = (...n: string[]) => fieldError(err, ...n);
  const general =
    isApiError(err) && Object.keys(err.fields).length === 0
      ? errorText(err)
      : fe("non_field_errors", "detail");

  const field = (
    k: keyof typeof f,
    label: string,
    opts: { type?: string; dir?: "ltr"; auto?: string; names?: string[] } = {},
  ) => (
    <label className="block space-y-1.5 text-sm">
      <span>{label}</span>
      <input
        type={opts.type ?? "text"}
        dir={opts.dir}
        autoComplete={opts.auto}
        value={f[k]}
        onChange={set(k)}
        aria-invalid={!!fe(...(opts.names ?? [k]))}
        className={cn(input, fe(...(opts.names ?? [k])) && "border-destructive")}
      />
      {fe(...(opts.names ?? [k])) && (
        <span className="text-xs text-destructive">{fe(...(opts.names ?? [k]))}</span>
      )}
    </label>
  );

  return (
    <div className="mx-auto max-w-md space-y-5 rounded-3xl bg-card/60 p-6 md:p-8">
      <div className="flex gap-2 rounded-full bg-muted p-1 text-sm">
        {(
          [
            ["login", "ورود"],
            ["register", "ثبت‌نام"],
          ] as const
        ).map(([k, l]) => (
          <button
            key={k}
            type="button"
            onClick={() => {
              setMode(k);
              setErr(null);
            }}
            className={cn(
              "flex-1 rounded-full py-2.5",
              mode === k ? "bg-primary text-primary-foreground" : "text-muted-foreground",
            )}
          >
            {l}
          </button>
        ))}
      </div>
      {reason && <p className="text-sm text-muted-foreground">{reason}</p>}
      <form onSubmit={(e) => void submit(e)} className="space-y-4" noValidate>
        {mode === "login" ? (
          <>
            {field("identifier", "ایمیل یا شماره موبایل", {
              dir: "ltr",
              auto: "username",
              names: ["identifier"],
            })}
            {field("password", "رمز عبور", {
              type: "password",
              dir: "ltr",
              auto: "current-password",
            })}
          </>
        ) : (
          <>
            <div className="grid grid-cols-2 gap-3">
              {field("first_name", "نام", { auto: "given-name" })}
              {field("last_name", "نام خانوادگی", { auto: "family-name" })}
            </div>
            {field("email", "ایمیل", { type: "email", dir: "ltr", auto: "email" })}
            {field("phone", "موبایل (اختیاری)", { dir: "ltr", auto: "tel" })}
            {field("password", "رمز عبور", { type: "password", dir: "ltr", auto: "new-password" })}
          </>
        )}
        {general && (
          <p role="alert" className="text-sm text-destructive">
            {general}
          </p>
        )}
        <button
          disabled={busy}
          className="w-full rounded-full bg-primary py-3.5 text-sm font-medium text-primary-foreground transition hover:opacity-90 disabled:opacity-60"
        >
          {busy ? "لطفاً صبر کنید…" : mode === "login" ? "ورود" : "ایجاد حساب"}
        </button>
      </form>
    </div>
  );
}
