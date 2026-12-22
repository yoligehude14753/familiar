// 出处：nanoMuse harness/desktop/src/window-permissions.ts（GPL-3.0-or-later，commit f86708a）；去掉了未用的 editContextMenu，加了通知
import type { WebContents } from "electron";
import { mediaPermissionAllowed, sameOrigin } from "./navigation";

/** Clipboard writes belong to the app's main page, never embedded content or workers. */
function clipboardWriteAllowed(permission: string, url: string | undefined, main: boolean, host: string | null): boolean {
  return permission === "clipboard-sanitized-write" && main && sameOrigin(url ?? "", host);
}

/** The Host's own page shows system notifications (web lib/notifyPrefs.ts); frames and other origins do not. */
export function notificationAllowed(permission: string, url: string | undefined, main: boolean, host: string | null): boolean {
  return permission === "notifications" && main && sameOrigin(url ?? "", host);
}

/** Install both permission paths; clipboard reads remain unavailable to page scripts. */
export function installWindowPermissions(contents: WebContents, hostUrl: () => string | null): void {
  contents.session.setPermissionRequestHandler((requester, permission, callback, details) => {
    const host = hostUrl();
    const media = details as Electron.MediaAccessPermissionRequest;
    callback(requester === contents && sameOrigin(contents.getURL(), host) && (
      clipboardWriteAllowed(permission, details.requestingUrl, details.isMainFrame, host) ||
      notificationAllowed(permission, details.requestingUrl, details.isMainFrame, host) ||
      mediaPermissionAllowed(permission, details.requestingUrl, media.securityOrigin, media.mediaTypes, host)
    ));
  });
  contents.session.setPermissionCheckHandler((requester, permission, origin, details) => {
    const host = hostUrl();
    if (requester !== contents || !sameOrigin(contents.getURL(), host) || !sameOrigin(origin, host)) return false;
    if (clipboardWriteAllowed(permission, details.requestingUrl, details.isMainFrame, host)) return true;
    if (notificationAllowed(permission, details.requestingUrl ?? origin, details.isMainFrame, host)) return true;
    return mediaPermissionAllowed(permission, origin, details.embeddingOrigin, [details.mediaType ?? "unknown"], host) &&
      (!details.securityOrigin || sameOrigin(details.securityOrigin, host));
  });
}
