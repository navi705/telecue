// Pure helpers that decide what to send to the host. No chrome.* access.

export function isHttpUrl(value) {
  if (typeof value !== "string") return false;
  try {
    const { protocol } = new URL(value);
    return protocol === "http:" || protocol === "https:";
  } catch {
    return false;
  }
}

/**
 * Pick the URL to play from a context menu click.
 * Order: the link, then the media source, then the frame, then the page; the first http(s) one wins
 * (a javascript: link or a blob: source falls through to the page).
 * Returns {url, title?, referer?} or null when none is http(s).
 */
export function chooseTarget(info, tab) {
  const url = [info.linkUrl, info.srcUrl, info.frameUrl, info.pageUrl].find(isHttpUrl);
  if (!url) return null;
  const target = { url };
  if (url === info.pageUrl) {
    if (tab?.title) target.title = tab.title;
  } else if (isHttpUrl(info.pageUrl)) {
    target.referer = info.pageUrl;
  }
  return target;
}

/** The target for "add the current tab": its URL and title, or null when it cannot be played. */
export function tabTarget(tab) {
  if (!tab || !isHttpUrl(tab.url)) return null;
  return tab.title ? { url: tab.url, title: tab.title } : { url: tab.url };
}
