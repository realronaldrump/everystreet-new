import assert from "node:assert/strict";
import test from "node:test";

import { readRepoFile, readTemplate } from "../helpers/fs-smoke.js";

function ruleBody(css, selector) {
  const start = css.indexOf(`${selector} {`);
  assert.notEqual(start, -1, `missing rule: ${selector}`);
  return css.slice(start, css.indexOf("}", start));
}

test("the notification sheet is positioned against the screen, not the header", () => {
  const base = readTemplate("base.html");
  const header = base.slice(base.indexOf('<header class="app-header"'), base.indexOf("</header>"));
  assert.ok(
    header.includes('id="notif-history-panel"'),
    "the bell's history panel renders inside the header"
  );

  // Layout, paint, content or strict containment would make the header the
  // containing block of the fixed phone sheet and push it above the screen.
  const appHeader = ruleBody(
    readRepoFile("static", "css", "layout", "header.css"),
    ".app-header"
  );
  assert.doesNotMatch(appHeader, /\bcontain:[^;]*\b(layout|paint|content|strict)\b/);
});

test("the phone notification sheet sits at the bottom above the bottom nav", () => {
  const css = readRepoFile("static", "css", "components", "notifications.css");
  const mobile = css.slice(css.indexOf("@media (width <= 600px)"));

  const sheet = ruleBody(mobile, ".notif-history-panel");
  assert.match(sheet, /position:\s*fixed/);
  assert.match(sheet, /bottom:\s*0/);
  assert.match(sheet, /env\(safe-area-inset-bottom/);

  const lifted = ruleBody(
    mobile,
    ".app-header:has(.notif-history-panel:not([hidden]))"
  );
  assert.match(lifted, /z-index:\s*var\(--z-drawer\)/);
});
