// Builds the per-platform caption map sent with a post.
// Only destinations that are selected and have a non-blank caption are included.
// Composer tab keys (e.g. TWITTER) are mapped to backend platform keys (e.g. X).

const TAB_TO_BACKEND: Record<string, string> = {
  TWITTER: 'X',
};

export function backendPlatform(tabKey: string): string {
  const key = tabKey.toUpperCase();
  return TAB_TO_BACKEND[key] ?? key;
}

export function captionsForSelection(
  variants: Record<string, string>,
  selectedPlatforms: string[],
): Record<string, string> {
  const selected = new Set(selectedPlatforms.map(backendPlatform));
  const out: Record<string, string> = {};
  for (const [tab, text] of Object.entries(variants)) {
    const platform = backendPlatform(tab);
    const trimmed = (text ?? '').trim();
    if (trimmed && selected.has(platform)) {
      out[platform] = trimmed;
    }
  }
  return out;
}
