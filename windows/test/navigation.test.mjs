// 出处：nanoMuse harness/desktop/tests/navigation.test.mjs（GPL-3.0-or-later，commit f86708a）
// Where the main window may navigate (src/navigation.ts): the Host's origin compared as a
// parsed URL, the shell's own pages from disk, http(s) to the browser, the rest dropped.
import assert from "node:assert/strict";
import { test } from "node:test";
import { installNavigationGuard, mediaPermissionAllowed, navigationGuard, navigationVerdict, ownPage, sameOrigin } from "../dist/navigation.js";

const HOST = "http://127.0.0.1:38421/?token=abc";
const OWN = "file:///opt/nanoMuse/resources/app.asar/resources";

test("the Host's origin is a parsed origin, not a prefix of the address", () => {
  assert.equal(sameOrigin("http://127.0.0.1:38421/", HOST), true);
  assert.equal(sameOrigin("http://127.0.0.1:38421/sessions/1#x", HOST), true);
  // the Host's origin as the user-info part of another host passed the old prefix test
  assert.equal(sameOrigin("http://127.0.0.1:38421@evil.example/", HOST), false);
  assert.equal(sameOrigin("http://127.0.0.1:384210/", HOST), false);
  assert.equal(sameOrigin("https://127.0.0.1:38421/", HOST), false);
  assert.equal(sameOrigin("http://localhost:38421/", HOST), false);
  assert.equal(sameOrigin("not a url", HOST), false);
  assert.equal(sameOrigin("http://127.0.0.1:38421/", null), false, "nothing is the Host's before it is up");
});

test("the Familiar site: user-info, sibling hosts and http downgrade are not ours", () => {
  const FAMILIAR = "https://familiar.yoliyoli.uk";
  assert.equal(sameOrigin("https://familiar.yoliyoli.uk/#/chat?s=1", FAMILIAR), true);
  assert.equal(sameOrigin("https://familiar.yoliyoli.uk@evil.example/", FAMILIAR), false);
  assert.equal(sameOrigin("https://familiar.yoliyoli.uk.evil.example/", FAMILIAR), false);
  assert.equal(sameOrigin("http://familiar.yoliyoli.uk/", FAMILIAR), false);
});

test("only the shell's own pages come from disk", () => {
  assert.equal(ownPage(`${OWN}/loading.html?lang=zh`, OWN), true);
  assert.equal(ownPage("file:///etc/passwd", OWN), false);
  assert.equal(ownPage(`${OWN}-other/x.html`, OWN), false, "a sibling directory with the same prefix is not ours");
  assert.equal(ownPage("http://127.0.0.1:38421/loading.html", OWN), false);
});

test("the verdict: stay, open outside, or drop", () => {
  assert.equal(navigationVerdict("http://127.0.0.1:38421/x", HOST, OWN), "allow");
  assert.equal(navigationVerdict(`${OWN}/loading.html`, HOST, OWN), "allow");
  assert.equal(navigationVerdict("https://nanomuse.cn/docs/desktop", HOST, OWN), "external");
  assert.equal(navigationVerdict("http://127.0.0.1:38421@evil.example/", HOST, OWN), "external", "to the browser, never into the window");
  assert.equal(navigationVerdict("javascript:alert(1)", HOST, OWN), "deny");
  assert.equal(navigationVerdict("file:///etc/passwd", HOST, OWN), "deny");
  assert.equal(navigationVerdict("data:text/html,<b>x</b>", HOST, OWN), "deny");
});

test("will-navigate and will-redirect share one guard (win_session_only_host)", () => {
  const registered = {};
  installNavigationGuard({ on: (name, listener) => { registered[name] = listener; } }, () => {});
  assert.ok(registered["will-navigate"], "will-navigate hooked");
  assert.equal(registered["will-redirect"], registered["will-navigate"], "a server redirect goes through the same check");
});

test("the guard cancels off-host top-level moves and hands http(s) to the browser", () => {
  const opened = [];
  const guard = navigationGuard({ hostUrl: () => HOST, ownResourcesHref: OWN, openExternal: (u) => opened.push(u) });
  const run = (url, extra = {}) => {
    let cancelled = false;
    guard({ url, preventDefault: () => { cancelled = true; }, ...extra });
    return cancelled;
  };
  assert.equal(run("http://127.0.0.1:38421/#/chat"), false, "same origin stays");
  assert.equal(run("https://evil.example/steal"), true, "a redirect to another site is cancelled");
  assert.deepEqual(opened, ["https://evil.example/steal"]);
  assert.equal(run("javascript:alert(1)"), true);
  assert.equal(opened.length, 1, "non-http is dropped, not opened");
  assert.equal(run("https://evil.example/frame", { isMainFrame: false }), false, "sub-frame redirects are not the main window's business");
  // the legacy (event, url) argument shape Electron still passes
  let legacyCancelled = false;
  guard({ preventDefault: () => { legacyCancelled = true; } }, "https://evil.example/legacy");
  assert.equal(legacyCancelled, true);
});

test("the special hook runs first and takes the navigation", () => {
  const seen = [];
  const guard = navigationGuard({ hostUrl: () => HOST, ownResourcesHref: OWN, openExternal: () => assert.fail("must not open"), special: (u) => { seen.push(u); return u === "app://familiar/__reopen"; } });
  let cancelled = false;
  guard({ url: "app://familiar/__reopen", preventDefault: () => { cancelled = true; } });
  assert.equal(cancelled, true);
  assert.deepEqual(seen, ["app://familiar/__reopen"]);
});

test("media permission is same-origin audio only", () => {
  const origin = "http://127.0.0.1:38421/dictation";
  assert.equal(mediaPermissionAllowed("media", origin, origin, ["audio"], HOST), true);
  assert.equal(mediaPermissionAllowed("media", origin, origin, ["video"], HOST), false);
  assert.equal(mediaPermissionAllowed("media", origin, origin, ["audio", "video"], HOST), false);
  assert.equal(mediaPermissionAllowed("media", origin, "https://evil.example/", ["audio"], HOST), false);
  assert.equal(mediaPermissionAllowed("media", "https://evil.example/", origin, ["audio"], HOST), false);
  assert.equal(mediaPermissionAllowed("geolocation", origin, origin, ["audio"], HOST), false);
  assert.equal(mediaPermissionAllowed("media", origin, origin, undefined, HOST), false, "no media type given");
  assert.equal(mediaPermissionAllowed("media", origin, origin, [], HOST), false);
  assert.equal(mediaPermissionAllowed("media", origin, undefined, ["audio"], HOST), true, "top-level frame has no embedding origin");
  assert.equal(mediaPermissionAllowed("media", origin, origin, ["audio"], null), false, "no Host yet");
});
