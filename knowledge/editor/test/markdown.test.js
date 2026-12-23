import assert from "node:assert/strict";
import { test } from "node:test";

import { build } from "esbuild";

const { outputFiles } = await build({
    stdin: { contents: 'export { Markdown } from "./src/markdown.jsx"; export { renderToStaticMarkup } from "react-dom/server"; export { createElement } from "react";', resolveDir: new URL("..", import.meta.url).pathname },
    bundle: true, write: false, format: "cjs", platform: "node", jsx: "automatic",
});
const module = { exports: {} };
new Function("module", "exports", "require", outputFiles[0].text)(module, module.exports, (await import("node:module")).createRequire(import.meta.url));
const { Markdown, renderToStaticMarkup, createElement } = module.exports;
const html = (text) => renderToStaticMarkup(createElement(Markdown, { text }));

test("an underscore inside a name is no emphasis", () => {
    assert.match(html("Replace NC_User with Team+NC_User"), /Replace NC_User with Team\+NC_User/);
    assert.match(html("a release _might_ include"), /<em>might<\/em>/);
});

test("a numbered list shows its numbers", () => {
    assert.match(html("1. Un\n2. Deux\n- Trois\n- [x] Fait"), /1\..*Un.*2\..*Deux.*•.*Trois.*☑.*Fait/);
});

test("a line may end after a slash between words, not inside an address", () => {
    assert.match(html("Teasers/Trailers"), /Teasers\/<wbr\/>Trailers/);
    assert.match(html("**value/success**"), /<strong>value\/<wbr\/>success<\/strong>/);
    assert.doesNotMatch(html("https://example.com/some/long/path 1/2"), /<wbr/);
});
