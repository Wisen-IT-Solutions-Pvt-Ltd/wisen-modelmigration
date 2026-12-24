import { describe, expect, it } from "vitest";
import { ms, num, pct, show, signed } from "../format";
import { href, parseRoute } from "../router";

describe("format", () => {
  it("never turns missing values into zero", () => {
    expect(pct(null)).toBe("n/a");
    expect(pct(undefined)).toBe("n/a");
    expect(ms(null)).toBe("n/a");
    expect(num(null)).toBe("n/a");
    expect(signed(null)).toBe("n/a");
  });

  it("formats rates, latency and signed changes", () => {
    expect(pct(0.9523)).toBe("95.2%");
    expect(ms(850)).toBe("850 ms");
    expect(ms(2100)).toBe("2.10 s");
    expect(signed(12.345, "%")).toBe("+12.3%");
    expect(signed(-3, " pts")).toBe("-3.0 pts");
  });

  it("renders evaluator values as bounded plain text", () => {
    expect(show({ a: 1 })).toBe('{"a":1}');
    expect(show("x".repeat(500), 10)).toHaveLength(10);
    expect(show(null)).toBe("");
  });
});

describe("router", () => {
  it("parses hash routes", () => {
    expect(parseRoute("#/migrations")).toEqual({ page: "migrations" });
    expect(parseRoute("#/migrations/mig_1")).toEqual({ page: "migration", id: "mig_1" });
    expect(parseRoute("#/runs/run%2F1")).toEqual({ page: "run", id: "run/1" });
    expect(parseRoute("#/datasets/ds_1")).toEqual({ page: "dataset", id: "ds_1" });
    expect(parseRoute("#/compare")).toEqual({ page: "compare", id: undefined });
    expect(parseRoute("#/nope")).toEqual({ page: "migrations" });
    expect(href("runs", "a/b")).toBe("#/runs/a%2Fb");
  });
});
