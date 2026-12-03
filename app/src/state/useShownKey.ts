import { useState } from "react";

/**
 * The key a page's read follows: the newest while the page shows, and while
 * hidden the last one it read, so a hidden page starts no reads and reads
 * once when it shows again after a change.
 */
export const shownKey = (shown: boolean, key: string, last: string | null) =>
  shown ? key : last;

/** `key` while the page shows; hidden, the last key it read under. */
export function useShownKey(shown: boolean, key: string) {
  const [last, setLast] = useState<string | null>(null);
  const next = shownKey(shown, key, last);
  if (next !== last) setLast(next);
  return next;
}
