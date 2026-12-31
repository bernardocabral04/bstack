import { describe, expect, test } from "bun:test";
import { formatDuration, parseDuration } from "./duration";
import cases from "./cases.json";

describe("duration", () => {
  test.each(cases as [string, number][])("%s", (text, seconds) => {
    expect(parseDuration(text)).toBe(seconds);
    expect(formatDuration(seconds)).toBe(text);
  });

  test("refuses malformed text", () => {
    for (const text of ["", "1", "1x", "-1s", "1m1h", "1s1s", "1.5h"]) {
      expect(() => parseDuration(text)).toThrow(RangeError);
    }
  });

  test("refuses values that lose precision", () => {
    expect(() => parseDuration("99999999999999999d")).toThrow(RangeError);
    expect(() => formatDuration(-1)).toThrow(RangeError);
  });

  test("runs without the caller's environment", () => {
    const names = Object.keys(process.env);
    expect(names.filter((name) => /CLAUDE|TOKEN|SECRET|KEY|PASSWORD/.test(name))).toEqual([]);
  });
});
