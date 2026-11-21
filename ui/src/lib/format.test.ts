import { describe, expect, it } from "vitest";
import {
  ParseError, compact, formatAmount, formatCell, formatDate, formatPercent, parseClipboard,
  parseInput, yearsText,
} from "./format";

describe("formatting", () => {
  it("formats amounts at each scale", () => {
    expect(formatAmount(350000)).toBe("350,000");
    expect(formatAmount(350000, "thousands")).toBe("350.0k");
    expect(formatAmount(1_587_000, "millions")).toBe("1.59m");
    expect(formatAmount(null)).toBe("—");
  });

  it("formats percentages to one decimal place", () => {
    expect(formatPercent(0.1590909)).toBe("15.9%");
    expect(formatPercent(undefined)).toBe("—");
  });

  it("formats dates the British way", () => {
    expect(formatDate("2022-03-01")).toBe("1 Mar 2022");
    expect(formatDate(null)).toBe("—");
  });

  it("formats cells by kind", () => {
    expect(formatCell(true, "bool")).toBe("Yes");
    expect(formatCell(24, "int")).toBe("24");
    expect(formatCell(null, "amount")).toBe("");
  });

  it("writes market shorthand", () => {
    expect(compact(200000)).toBe("200k");
    expect(compact(1500000)).toBe("1.5m");
    expect(yearsText([2022, 2023])).toBe("2022 to 2023");
  });
});

describe("parsing what the user typed", () => {
  it("reads amounts with separators and suffixes", () => {
    expect(parseInput("300,000", "amount")).toBe(300000);
    expect(parseInput("250k", "amount")).toBe(250000);
    expect(parseInput("1.2m", "amount")).toBe(1200000);
    expect(parseInput("£ 1,000", "amount")).toBe(1000);
    expect(parseInput("", "amount")).toBeNull();
    expect(() => parseInput("abc", "amount")).toThrow(ParseError);
  });

  it("reads whole numbers only for int columns", () => {
    expect(parseInput("24", "int")).toBe(24);
    expect(() => parseInput("2.5", "int")).toThrow(ParseError);
  });

  it("reads ISO and day-first dates and rejects impossible ones", () => {
    expect(parseInput("2022-03-01", "date")).toBe("2022-03-01");
    expect(parseInput("01/03/2022", "date")).toBe("2022-03-01");
    expect(() => parseInput("31/02/2022", "date")).toThrow(ParseError);
    expect(() => parseInput("March", "date")).toThrow(ParseError);
  });

  it("reads yes and no", () => {
    expect(parseInput("Yes", "bool")).toBe(true);
    expect(parseInput("n", "bool")).toBe(false);
    expect(() => parseInput("maybe", "bool")).toThrow(ParseError);
  });

  it("keeps text, blank as null", () => {
    expect(parseInput(" Closed ", "text")).toBe("Closed");
    expect(parseInput("", "text")).toBeNull();
  });
});

describe("reading the clipboard", () => {
  it("reads Excel's tab-separated rows and drops the last line break", () => {
    expect(parseClipboard("1\t2\r\n3\t4\r\n")).toEqual([["1", "2"], ["3", "4"]]);
  });

  it("keeps empty cells and a single value", () => {
    expect(parseClipboard("a\t\tc")).toEqual([["a", "", "c"]]);
    expect(parseClipboard("250,000")).toEqual([["250,000"]]);
  });

  it("reads quoted cells with tabs, new lines and quotes", () => {
    expect(parseClipboard('"x\ty"\t"say ""hi"""\n"two\nlines"\tz')).toEqual([
      ["x\ty", 'say "hi"'], ["two\nlines", "z"],
    ]);
  });
});
