const UNITS = { d: 86_400, h: 3_600, m: 60, s: 1 } as const;

/** Seconds in a duration such as "1h30m". Units go from largest to smallest, once each. */
export function parseDuration(text: string): number {
  const match = /^(?:(\d+)d)?(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?$/.exec(text);
  if (!text || !match) throw new RangeError(`Invalid duration: ${text}`);
  const seconds = Object.values(UNITS).reduce((sum, size, i) => sum + Number(match[i + 1] ?? 0) * size, 0);
  if (!Number.isSafeInteger(seconds)) throw new RangeError(`Duration too long: ${text}`);
  return seconds;
}

export function formatDuration(seconds: number): string {
  if (!Number.isSafeInteger(seconds) || seconds < 0) throw new RangeError(`Invalid seconds: ${seconds}`);
  let rest = seconds;
  let out = "";
  for (const [unit, size] of Object.entries(UNITS)) {
    const count = Math.floor(rest / size);
    rest %= size;
    if (count) out += `${count}${unit}`;
  }
  return out || "0s";
}
