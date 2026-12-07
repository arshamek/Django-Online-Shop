/** Maral AI assistant. Live = POST /ai/chat (signed-in customers); the scripted demo twin is development-only. */
import { aiApi } from "../api/endpoints";
import { DEMO_MODE } from "../api/env";
import type { ApiAIChat } from "../api/types";

export interface AssistantItem {
  key: string;
  kind: string;
  externalUrl: string | null;
  title: string;
  brand: string;
  image: string | null;
  slug: string | null;
  priceToman: number | null;
  originalLabel: string | null;
  sourceName: string;
  ref: { source: string; id: string };
}
export interface AssistantComparison {
  titles: string[];
  rows: { attribute: string; values: string[] }[];
}
export interface AssistantReply {
  conversationId: string | null;
  text: string;
  items: AssistantItem[];
  comparison: AssistantComparison | null;
  demo: boolean;
}
export interface AssistantTurn {
  from: "bot" | "me";
  text: string;
}
export interface AssistantSource {
  send(
    i: {
      message: string;
      conversationId?: string | undefined;
      refs?: { source: string; id: string }[] | undefined;
      language: string;
      preferredSources?: string[] | undefined;
    },
    o?: { signal?: AbortSignal | undefined },
  ): Promise<AssistantReply>;
  history(id: string, o?: { signal?: AbortSignal | undefined }): Promise<AssistantTurn[]>;
}

const show = (v: unknown): string => {
  if (v === null || v === undefined) return "—";
  if (Array.isArray(v)) return v.map(show).join("، ");
  if (typeof v === "object") {
    const o = v as { amount?: string; currency?: string; status?: string };
    if (o.amount !== undefined)
      return `${Number(o.amount).toLocaleString("fa-IR")} ${o.currency === "IRT" ? "تومان" : (o.currency ?? "")}`.trim();
    if (o.status !== undefined) return String(o.status);
    return "—";
  }
  return String(v);
};

export function mapReply(r: ApiAIChat): AssistantReply {
  const items: AssistantItem[] = r.products.map((p) => {
    const est = p.prices.estimated_maral;
    const orig = p.prices.original;
    return {
      key: `${p.ref.source}:${p.ref.id}`,
      kind: p.kind,
      externalUrl: p.product_url ?? null,
      title: p.title,
      brand: p.brand ?? "",
      ref: p.ref,
      image: p.images?.[0]?.thumbnail_url || p.images?.[0]?.url || null,
      slug: p.maral.slug,
      sourceName: p.source.name,
      priceToman: est?.amount && est.status === "listed" ? Number(est.amount) : null,
      originalLabel: orig?.amount
        ? `${Number(orig.amount).toLocaleString("fa-IR")} ${orig.currency ?? ""}`
        : null,
    };
  });
  const c = r.comparison as
    | { products?: { title?: string }[]; rows?: { attribute: string; values: unknown[] }[] }
    | null
    | undefined;
  const hidden = new Set(["source", "price_status", "snapshot_age"]);
  return {
    conversationId: r.conversation_id,
    text: r.assistant_message,
    items,
    demo: r.demo_mode,
    comparison: c?.rows
      ? {
          titles: (c.products ?? []).map((x) => x.title ?? ""),
          rows: c.rows
            .filter((x) => !hidden.has(x.attribute))
            .map((x) => ({ attribute: x.attribute, values: x.values.map(show) })),
        }
      : null,
  };
}

const live: AssistantSource = {
  async send(i, o) {
    return mapReply(
      await aiApi.chat(
        {
          message: i.message,
          conversation_id: i.conversationId,
          language: i.language,
          product_references: i.refs,
          preferred_sources: i.preferredSources,
        },
        o,
      ),
    );
  },
  async history(id, o) {
    const c = await aiApi.conversation(id, o);
    return c.messages.map((m) => ({ from: m.role === "user" ? "me" : "bot", text: m.content }));
  },
};

let demo: Promise<AssistantSource> | null = null;
export async function assistant(): Promise<AssistantSource> {
  if (import.meta.env.DEV && DEMO_MODE) {
    demo ??= import("../demo/demo-assistant").then((m) => m.demoAssistant);
    return demo;
  }
  return live;
}
