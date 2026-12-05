import { describe, expect, it } from "vitest";
import { demoProducts, finalOf, shippingFor } from "@/lib/demo/demo-data";

// The old mock pricing rules, kept as a regression test of the dev-only demo catalogue.
describe("demo catalogue rules (development only)", () => {
  it("applies discount percent to the Toman price", () => {
    const p1 = demoProducts.find((p) => p.id === "p1")!; // 18.4M, 20%
    expect(p1.finalToman).toBe(14_720_000);
    expect(finalOf(p1)).toBe(14_720_000);
  });
  it("ships free from 20M Toman", () => {
    expect(shippingFor(20_000_000)).toBe(0);
    expect(shippingFor(5_000_000)).toBe(450_000);
  });
});
