import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

const readWidget = (name) =>
  readFile(new URL(`../every_street_mcp/${name}`, import.meta.url), "utf8");

test("action widget keeps commit behind an explicit click", async () => {
  const source = await readWidget("action_review.html");
  assert.match(source, /Confirm action/);
  assert.match(source, /addEventListener\('click'/);
  assert.match(source, /commit_every_street_action/);
  assert.match(source, /action_token/);
  assert.doesNotMatch(source, /setTimeout\([^)]*commit_every_street_action/);
});
