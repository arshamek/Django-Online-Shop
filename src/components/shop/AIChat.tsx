import { Link } from "@tanstack/react-router";
import { Minus, Send, Sparkles, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { toman } from "@/lib/shop-data";
import { useShop } from "@/lib/shop-store";
import { useAuth } from "@/lib/auth";
import { assistant, type AssistantComparison, type AssistantItem } from "@/lib/data/assistant";
import { errorText, isApiError } from "@/lib/api/errors";
import { cn } from "@/lib/utils";

interface Msg {
  from: "bot" | "me";
  text: string;
  items?: AssistantItem[];
  comparison?: AssistantComparison;
  error?: boolean;
  retry?: string;
}

const suggestions = [
  "یه کتونی زیر ۵ میلیون پیشنهاد بده.",
  "جدیدترین کیف‌های زنانه رو نشون بده.",
  "بین این دو محصول مقایسه انجام بده.",
  "برای استایل زمستونی چی پیشنهاد می‌کنی؟",
];
const LABELS: Record<string, string> = {
  brand: "برند",
  category: "دسته",
  estimated_price: "قیمت تخمینی",
  original_price: "قیمت مبدأ",
  availability: "موجودی",
  sizes: "سایزها",
  colors: "رنگ‌ها",
};
const GREETING: Msg = {
  from: "bot",
  text: "سلام! من دستیار هوشمند مارال هستم. برای پیدا کردن بهترین محصول کمکت می‌کنم.",
};
const CONV_KEY = "maral-ai-conversation";

export function AIChat() {
  const { chatOpen, setChatOpen, lang } = useShop();
  const auth = useAuth();
  const signedIn = auth.status === "authenticated";
  const [msgs, setMsgs] = useState<Msg[]>([GREETING]);
  const [typing, setTyping] = useState(false);
  const [input, setInput] = useState("");
  const [sourceChoice, setSourceChoice] = useState<"both" | "trendyol" | "namshi">("both");
  const [demoReply, setDemoReply] = useState<boolean | null>(null);
  const conv = useRef<string | undefined>(undefined);
  const abort = useRef<AbortController | null>(null);
  const restored = useRef(false);
  const end = useRef<HTMLDivElement>(null);
  useEffect(() => {
    end.current?.scrollIntoView({ behavior: "smooth" });
  }, [msgs, typing]);
  useEffect(() => () => abort.current?.abort(), []);

  // Message history: the conversation lives on the server; reopen it for the signed-in customer.
  useEffect(() => {
    if (!chatOpen || !signedIn || restored.current) return;
    restored.current = true;
    let id: string | null = null;
    try {
      id = localStorage.getItem(CONV_KEY);
    } catch {
      /* ignore */
    }
    if (!id) return;
    conv.current = id;
    const ctl = new AbortController();
    void assistant()
      .then((a) => a.history(id!, { signal: ctl.signal }))
      .then((turns) => {
        if (turns.length) setMsgs([GREETING, ...turns]);
      })
      .catch((e: unknown) => {
        if (isApiError(e) && e.kind === "not_found") {
          conv.current = undefined;
          try {
            localStorage.removeItem(CONV_KEY);
          } catch {
            /* ignore */
          }
        }
      });
    return () => ctl.abort();
  }, [chatOpen, signedIn]);
  useEffect(() => {
    if (!signedIn && auth.status !== "loading") {
      restored.current = false;
      conv.current = undefined;
      setMsgs([GREETING]);
    }
  }, [signedIn, auth.status]);

  const send = async (t: string, refs?: { source: string; id: string }[]) => {
    if (!t.trim() || typing || !signedIn) return;
    setMsgs((m) => [...m.filter((x) => !x.error), { from: "me", text: t }]);
    setInput("");
    setTyping(true);
    abort.current?.abort();
    const ctl = new AbortController();
    abort.current = ctl;
    try {
      const a = await assistant();
      const r = await a.send(
        {
          message: t,
          conversationId: conv.current,
          refs,
          language: lang,
          preferredSources: sourceChoice === "both" ? ["trendyol", "namshi"] : [sourceChoice],
        },
        { signal: ctl.signal },
      );
      if (r.conversationId) {
        conv.current = r.conversationId;
        try {
          localStorage.setItem(CONV_KEY, r.conversationId);
        } catch {
          /* ignore */
        }
      }
      setDemoReply(r.demo);
      setMsgs((m) => [
        ...m,
        {
          from: "bot",
          text: r.text,
          ...(r.items.length && { items: r.items }),
          ...(r.comparison && { comparison: r.comparison }),
        },
      ]);
    } catch (e) {
      if (isApiError(e) && e.kind === "aborted") return;
      setMsgs((m) => [...m, { from: "bot", text: errorText(e), error: true, retry: t }]);
    } finally {
      setTyping(false);
    }
  };

  return (
    <>
      {!chatOpen && (
        <button
          onClick={() => setChatOpen(true)}
          className="glass fixed bottom-6 end-6 z-40 flex items-center gap-2 rounded-full bg-background/70 py-2 pe-5 ps-2 shadow-soft transition hover:scale-105 max-md:hidden"
        >
          <span className="grid size-10 place-items-center rounded-full bg-ink text-ink-foreground">
            <Sparkles className="size-4" />
          </span>
          <span className="text-sm font-medium" dir="ltr">
            Maral AI
          </span>
        </button>
      )}
      <div
        className={cn(
          "glass fixed bottom-4 end-4 z-[65] flex h-[min(620px,calc(100vh-6rem))] w-[calc(100%-2rem)] max-w-sm origin-bottom-left flex-col overflow-hidden rounded-3xl bg-background/85 transition-all duration-300",
          chatOpen ? "scale-100 opacity-100" : "pointer-events-none scale-90 opacity-0",
        )}
      >
        <header className="flex items-center gap-3 border-b p-4">
          <span className="grid size-10 place-items-center rounded-full bg-ink text-ink-foreground">
            <Sparkles className="size-4" />
          </span>
          <div className="flex-1">
            <p className="font-semibold" dir="ltr" style={{ textAlign: "right" }}>
              Maral AI
            </p>
            <p className="text-xs text-success">● آنلاین{demoReply ? " (حالت نمایشی)" : ""}</p>
          </div>
          <button
            aria-label="کوچک کردن"
            onClick={() => setChatOpen(false)}
            className="grid size-8 place-items-center rounded-full hover:bg-muted"
          >
            <Minus className="size-4" />
          </button>
          <button
            aria-label="بستن گفتگو"
            onClick={() => {
              setChatOpen(false);
              abort.current?.abort();
              setTyping(false);
              conv.current = undefined;
              try {
                localStorage.removeItem(CONV_KEY);
              } catch {
                /* ignore */
              }
              setMsgs([GREETING]);
            }}
            className="grid size-8 place-items-center rounded-full hover:bg-muted"
          >
            <X className="size-4" />
          </button>
        </header>
        <div className="flex-1 space-y-3 overflow-y-auto p-4">
          {msgs.map((m, i) => (
            <div
              key={i}
              className={cn(
                "flex flex-col gap-2 animate-in fade-in slide-in-from-bottom-2",
                m.from === "me" ? "items-end" : "items-start",
              )}
            >
              <div
                className={cn(
                  "max-w-[85%] rounded-2xl px-4 py-2.5 text-sm leading-7",
                  m.from === "me"
                    ? "rounded-bl-sm bg-ink text-ink-foreground"
                    : "rounded-br-sm bg-card",
                  m.error && "border border-destructive/40 text-destructive",
                )}
                dir="auto"
              >
                {m.text}
                {m.retry && (
                  <button
                    onClick={() => void send(m.retry!)}
                    className="mt-1 block text-xs underline underline-offset-4"
                  >
                    تلاش دوباره
                  </button>
                )}
              </div>
              {m.items && (
                <div className="no-scrollbar flex w-full gap-2 overflow-x-auto">
                  {m.items.map((p) => {
                    const body = (
                      <>
                        {p.image ? (
                          <img
                            src={p.image}
                            alt=""
                            className="aspect-square w-full rounded-xl object-cover"
                          />
                        ) : (
                          <div className="aspect-square w-full rounded-xl bg-muted" />
                        )}
                        <p className="mt-1.5 line-clamp-1" dir="auto">
                          {p.title}
                        </p>
                        {p.description && (
                          <p className="mt-1 line-clamp-2 text-[10px] leading-4 text-muted-foreground" dir="auto">
                            {p.description}
                          </p>
                        )}
                        <p className="font-semibold">
                          {p.priceToman !== null
                            ? toman(p.priceToman)
                            : p.originalLabel
                              ? `قیمت مبدأ: ${p.originalLabel}`
                              : "قیمت نامشخص"}
                        </p>
                        {p.slug === null && (
                          <p className="text-[10px] text-muted-foreground">
                            فقط جهت اطلاع · {p.sourceName}
                          </p>
                        )}
                      </>
                    );
                    return p.slug ? (
                      <Link
                        key={p.key}
                        to="/product/$id"
                        params={{ id: p.slug }}
                        onClick={() => setChatOpen(false)}
                        className="w-32 shrink-0 rounded-2xl bg-card p-2 text-xs hover:shadow-soft"
                      >
                        {body}
                      </Link>
                    ) : p.productUrl ? (
                      <a
                        key={p.key}
                        href={p.productUrl}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="w-32 shrink-0 rounded-2xl bg-card p-2 text-xs hover:shadow-soft"
                      >
                        {body}
                      </a>
                    ) : (
                      <div key={p.key} className="w-32 shrink-0 rounded-2xl bg-card p-2 text-xs">
                        {body}
                      </div>
                    );
                  })}
                </div>
              )}
              {m.items && m.items.length >= 2 && i === msgs.length - 1 && !typing && (
                <button
                  onClick={() =>
                    void send(
                      "این محصولات را با هم مقایسه کن.",
                      m.items!.slice(0, 3).map((p) => p.ref),
                    )
                  }
                  className="rounded-full border bg-card/60 px-3 py-1.5 text-xs transition hover:border-accent hover:text-accent"
                >
                  مقایسه‌ی این محصولات
                </button>
              )}
              {m.comparison && (
                <div className="w-full overflow-x-auto rounded-2xl bg-card p-3 text-xs">
                  <table className="w-full text-start">
                    <thead>
                      <tr>
                        <th className="pb-2 text-start font-medium text-muted-foreground" />
                        {m.comparison.titles.map((t, k) => (
                          <th key={k} className="pb-2 text-start font-medium" dir="auto">
                            {t}
                          </th>
                        ))}
                      </tr>
                    </thead>
                    <tbody>
                      {m.comparison.rows.map((r) => (
                        <tr key={r.attribute} className="border-t">
                          <td className="py-1.5 pe-2 text-muted-foreground">
                            {LABELS[r.attribute] ?? r.attribute}
                          </td>
                          {r.values.map((v, k) => (
                            <td key={k} className="py-1.5 pe-2" dir="auto">
                              {v}
                            </td>
                          ))}
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          ))}
          {typing && (
            <div className="flex w-fit gap-1 rounded-2xl bg-card px-4 py-3">
              {[0, 1, 2].map((i) => (
                <span
                  key={i}
                  className="size-1.5 animate-blink rounded-full bg-muted-foreground"
                  style={{ animationDelay: `${i * 0.2}s` }}
                />
              ))}
            </div>
          )}
          {msgs.length === 1 && (
            <div className="flex flex-col items-start gap-2 pt-2">
              {signedIn &&
                suggestions.map((s) => (
                  <button
                    key={s}
                    onClick={() => void send(s)}
                    className="rounded-full border bg-card/60 px-3 py-1.5 text-xs transition hover:border-accent hover:text-accent"
                  >
                    {s}
                  </button>
                ))}
            </div>
          )}
          {!signedIn && auth.status !== "loading" && (
            <div className="rounded-2xl bg-card p-4 text-sm leading-7">
              {auth.configured ? (
                <>
                  برای گفت‌وگو با دستیار هوشمند، وارد حساب کاربری شوید.{" "}
                  <Link
                    to="/account"
                    onClick={() => setChatOpen(false)}
                    className="underline underline-offset-4"
                  >
                    ورود / ثبت‌نام
                  </Link>
                </>
              ) : (
                "دستیار هوشمند بدون اتصال به سرور در دسترس نیست."
              )}
            </div>
          )}
          <div ref={end} />
        </div>
        <form
          onSubmit={(e) => {
            e.preventDefault();
            void send(input);
          }}
          className="flex flex-col gap-2 border-t p-3"
        >
          <div className="flex items-center gap-1.5 text-[11px]">
            <span className="me-1 text-muted-foreground">جستجو در:</span>
            {(
              [
                ["both", "هر دو سایت"],
                ["trendyol", "Trendyol"],
                ["namshi", "Namshi"],
              ] as const
            ).map(([value, label]) => (
              <button
                key={value}
                type="button"
                disabled={!signedIn || typing}
                onClick={() => setSourceChoice(value)}
                aria-pressed={sourceChoice === value}
                className={cn(
                  "rounded-full border px-2.5 py-1 transition",
                  sourceChoice === value
                    ? "border-primary bg-primary/10 text-primary"
                    : "border-border bg-card/60 text-muted-foreground hover:text-foreground",
                )}
              >
                {label}
              </button>
            ))}
          </div>
          <div className="flex items-center gap-2">
            <input
              value={input}
              disabled={!signedIn}
              onChange={(e) => setInput(e.target.value)}
              placeholder={signedIn ? "سوالت رو بپرس…" : "برای شروع وارد شوید"}
              className="flex-1 rounded-full bg-card px-4 py-2.5 text-sm outline-none focus:ring-2 focus:ring-ring"
            />
            <button
              aria-label="ارسال"
              disabled={!signedIn || typing}
              className="grid size-10 place-items-center rounded-full bg-primary text-primary-foreground disabled:opacity-50"
            >
              <Send className="size-4 -scale-x-100" />
            </button>
          </div>
        </form>
      </div>
    </>
  );
}
