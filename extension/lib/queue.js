// Pure helpers over the host's state object. No chrome.* access.

/** Items after the current one (all items when nothing is current yet). */
export function upcomingCount(queue) {
  const items = Array.isArray(queue?.items) ? queue.items : [];
  const cur = Number.isInteger(queue?.cur) ? Math.max(queue.cur, -1) : -1;
  return Math.max(0, items.length - cur - 1);
}

/** The queue item shown as "now playing": the loaded one, else the current one. Null for external media. */
export function nowItem(state) {
  const items = state?.queue?.items ?? [];
  const player = state?.player;
  if (player?.external) return null;
  if (player?.item != null) {
    const loaded = items.find((it) => it.id === player.item);
    if (loaded) return loaded;
  }
  return items[state?.queue?.cur] ?? null;
}

/** What to call an item before and after it is resolved. */
export function itemTitle(item) {
  return item.title || item.url || "";
}

/**
 * Index for the host's "move" command (the item's position after it is taken out and put back)
 * when the item at `from` is dropped before or after the item at `over`.
 */
export function moveIndex(from, over, after) {
  const to = after ? over + 1 : over;
  return from < to ? to - 1 : to;
}
