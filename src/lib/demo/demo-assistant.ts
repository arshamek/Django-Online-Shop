/** DEVELOPMENT-ONLY scripted assistant (the original canned replies). No AI provider involved. */
import type { AssistantItem, AssistantSource } from "../data/assistant";
import type { Product } from "../shop-data";
import { demoProducts } from "./demo-data";

const item = (p: Product): AssistantItem => ({
  key: p.id,
  title: p.name,
  brand: p.brand,
  image: p.thumbs[0] ?? null,
  slug: p.slug,
  priceToman: p.finalToman,
  originalLabel: null,
  sourceName: p.sourceName,
  ref: { source: "maral", id: p.id },
  productUrl: null,
  description: null,
});
const by = (...ids: string[]) => demoProducts.filter((p) => ids.includes(p.id));

function script(q: string): { text: string; items: Product[] } {
  if (q.includes("کتونی") || q.includes("کفش"))
    return {
      text: "این دو کتانی زیر ۵ میلیون تومان هستند و هر دو سبک و راحت‌اند:",
      items: demoProducts.filter((p) => p.category === "shoes" && p.finalToman < 5_000_000),
    };
  if (q.includes("کیف"))
    return {
      text: "جدیدترین کیف‌های کالکشن این فصل:",
      items: demoProducts.filter((p) => p.category === "bags"),
    };
  if (q.includes("مقایسه"))
    return {
      text: "مقایسه کیف دستی چرم و کیف کوئیلت: اولی ساختارمند و رسمی‌تر است، دومی برای مهمانی مناسب‌تر است.",
      items: by("p3", "p4"),
    };
  if (q.includes("زمست"))
    return {
      text: "برای زمستان یک پالتو بلند، بافت یقه‌اسکی و بوت چلسی ترکیبی بی‌نقص می‌سازند:",
      items: by("p1", "p2", "p6"),
    };
  return {
    text: "متوجه شدم! این‌ها محبوب‌ترین انتخاب‌های این هفته هستند:",
    items: demoProducts.slice(0, 3),
  };
}

export const demoAssistant: AssistantSource = {
  send: (i) =>
    new Promise((resolve) =>
      setTimeout(() => {
        const r = script(i.message);
        resolve({
          conversationId: "demo",
          text: r.text,
          items: r.items.map(item),
          comparison: null,
          demo: true,
        });
      }, 900),
    ),
  history: async () => [],
};
