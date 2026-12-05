import { describe, expect, it } from "vitest";
import { formatAge, formatValue } from "./format";

describe("telemetry formatting", () => {
  it("renders unavailable or non-finite readings as N/A", () => {
    expect(formatValue(null)).toBe("N/A");
    expect(formatValue(Number.NaN)).toBe("N/A");
  });

  it("formats measured values and telemetry age", () => {
    expect(formatValue(12.345, 1, " m")).toBe("12.3 m");
    expect(formatAge(null)).toBe("N/A");
  });
});
