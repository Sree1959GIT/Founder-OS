/** F139: the provider a key's prefix belongs to ("AIza…" is Gemini), or null when its start is not known. */
export function providerOfKey(
  shapes: { prefix: string; preset: string }[] | undefined,
  key: string,
): string | null {
  const k = key.trim();
  return shapes?.find((s) => k.startsWith(s.prefix))?.preset ?? null;
}
