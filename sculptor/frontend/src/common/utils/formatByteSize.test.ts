import { describe, expect, it } from "vitest";

import { formatByteSize } from "./formatByteSize.ts";

describe("formatByteSize", () => {
  it("quotes a size in decimal units, so a megabyte is a million bytes", () => {
    expect(formatByteSize(253_256_336)).toBe("253 MB");
    expect(formatByteSize(69_238_143)).toBe("69 MB");
    expect(formatByteSize(1_500_000_000)).toBe("1.5 GB");
    expect(formatByteSize(2_000)).toBe("2 kB");
  });

  it("gives one decimal place below ten of a unit, and whole numbers from ten up", () => {
    expect(formatByteSize(5_340_000)).toBe("5.3 MB");
    expect(formatByteSize(9_960_000)).toBe("10 MB");
    expect(formatByteSize(10_400_000)).toBe("10 MB");
  });

  it("moves up a unit rather than quoting a thousand of one", () => {
    expect(formatByteSize(999_700)).toBe("1 MB");
    expect(formatByteSize(999_999_999)).toBe("1 GB");
  });

  it("counts single bytes below a kilobyte", () => {
    expect(formatByteSize(0)).toBe("0 B");
    expect(formatByteSize(999)).toBe("999 B");
  });
});
