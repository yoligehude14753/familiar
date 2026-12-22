// 出处：nanoMuse harness/desktop/src/navigation.ts（GPL-3.0-or-later，commit f86708a）
/**
 * Where the main window may go. It shows the Host's web app and nothing else from the
 * network: a navigation stays inside the Host's origin, or is one of the shell's own pages
 * from disk (the loading page); anything else is opened in the person's browser when it is
 * http(s), and dropped otherwise. Pure functions, so the tests can drive them without Electron.
 */

/** The only links that leave the app: http(s) with a host. */
export const EXTERNAL_URL = /^https?:\/\/[^/]/;

/** Electron 主进程写进 UA 的能力标记；web 只按它决定是否展示平台分享快捷按钮。 */
export const PLATFORM_SHARE_UA_TOKEN = "FamiliarSharePlatforms/1";

/** Fixed platform schemes for annual-report share buttons. Exact matches only: no arbitrary scheme/URL/path. */
export const PLATFORM_SHARE_URLS = Object.freeze([
  "weixin://",
  "xhsdiscover://",
  "mqq://",
  "feishu://",
]) as readonly string[];

export function isPlatformShareUrl(url: string): boolean {
  return PLATFORM_SHARE_URLS.includes(url);
}

export type WindowOpenTarget = "browser" | "platform" | "deny";

/** Pure policy for window.open (setWindowOpenHandler): browser http(s), fixed platform share targets, or drop. */
export function windowOpenTarget(url: string): WindowOpenTarget {
  if (EXTERNAL_URL.test(url)) return "browser";
  if (isPlatformShareUrl(url)) return "platform";
  return "deny";
}

/** Electron setWindowOpenHandler body: invoke native open only for the allowlisted browser/platform targets. */
export function handleWindowOpen(url: string, openExternal: (url: string) => void): { action: "deny" } {
  if (windowOpenTarget(url) !== "deny") openExternal(url);
  return { action: "deny" };
}

/**
 * Whether `url` is on `hostUrl`'s origin (scheme, host and port), compared as parsed URLs:
 * a prefix test let `http://127.0.0.1:38421@evil.example/` through, the Host's origin
 * standing as the user-info part of another host's address.
 */
export function sameOrigin(url: string, hostUrl: string | null): boolean {
  if (!hostUrl) return false;
  const a = originOf(url);
  return a !== null && a === originOf(hostUrl);
}

/**
 * The origin of an http(s) URL, or of the shell's own `app:` scheme (the bundled first-open page);
 * null for everything else. Node gives every other scheme the opaque origin "null", which would
 * make `javascript:` or `data:` "same origin" as an `app:` page.
 */
export function originOf(url: string): string | null {
  try {
    const u = new URL(url);
    if (u.protocol === "http:" || u.protocol === "https:") return u.origin;
    if (u.protocol === "app:" && u.host && !u.username && !u.password) return `app://${u.host}`;
    return null;
  } catch {
    return null;
  }
}

/** Whether `url` is one of the shell's own pages: a `file:` URL under `ownResources` (a directory path). */
export function ownPage(url: string, ownResourcesHref: string): boolean {
  if (!url.startsWith("file:")) return false;
  const base = ownResourcesHref.endsWith("/") ? ownResourcesHref : `${ownResourcesHref}/`;
  return url.startsWith(base);
}

export type NavigationVerdict = "allow" | "external" | "deny";

/** What `will-navigate` does with `url`: let it through, hand it to the browser, or drop it. */
export function navigationVerdict(url: string, hostUrl: string | null, ownResourcesHref: string): NavigationVerdict {
  if (sameOrigin(url, hostUrl) || ownPage(url, ownResourcesHref)) return "allow";
  return EXTERNAL_URL.test(url) ? "external" : "deny";
}

/** The part of a navigation event the guard needs (Electron passes the URL both on the event and as the second argument). */
export interface NavigationEvent {
  preventDefault(): void;
  url?: string;
  isMainFrame?: boolean;
}

export type NavigationListener = (event: NavigationEvent, url?: string, isInPlace?: boolean, isMainFrame?: boolean) => void;

/**
 * The one handler for every way the main window's top page can move: `will-navigate` (links, location changes)
 * and `will-redirect` (a server redirect, which `will-navigate` never sees). Anything `navigationVerdict` does not
 * allow is cancelled; http(s) goes to the browser. `special` runs first and returns true when it took the navigation
 * (the crash page's reopen link). Sub-frame redirects are left alone: iframes never get the bridge or the session.
 */
export function navigationGuard(opts: {
  hostUrl: () => string | null;
  ownResourcesHref: string;
  openExternal: (url: string) => void;
  special?: (url: string) => boolean;
}): NavigationListener {
  return (event, legacyUrl, _isInPlace, legacyMainFrame) => {
    const url = event.url ?? legacyUrl ?? "";
    if ((event.isMainFrame ?? legacyMainFrame) === false) return;
    if (opts.special?.(url)) {
      event.preventDefault();
      return;
    }
    const verdict = navigationVerdict(url, opts.hostUrl(), opts.ownResourcesHref);
    if (verdict === "allow") return;
    event.preventDefault();
    if (verdict === "external") opts.openExternal(url);
  };
}

/** Hooks the same guard onto both events, so a redirect cannot take a path the navigation check never sees. */
export function installNavigationGuard(contents: { on(event: "will-navigate" | "will-redirect", listener: NavigationListener): unknown }, guard: NavigationListener): void {
  contents.on("will-navigate", guard);
  contents.on("will-redirect", guard);
}

/** Only same-origin, audio-only capture is available to the Host's dictation UI. */
export function mediaPermissionAllowed(
  permission: string,
  requestingUrl: string,
  embeddingOrigin: string | undefined,
  mediaTypes: readonly string[] | undefined,
  hostUrl: string | null,
): boolean {
  return (
    permission === "media" &&
    sameOrigin(requestingUrl, hostUrl) &&
    (!embeddingOrigin || sameOrigin(embeddingOrigin, hostUrl)) &&
    mediaTypes?.length === 1 &&
    mediaTypes[0] === "audio"
  );
}
