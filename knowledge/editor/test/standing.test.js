import assert from "node:assert/strict";
import { test } from "node:test";

import { build } from "esbuild";

const { outputFiles: [{ text }] } = await build({
    stdin: { contents: 'export { Standing, TaskBody } from "./src/nodes.jsx"; export { Inline } from "./src/noteRecords.jsx"; export { renderToStaticMarkup } from "react-dom/server"; export { createElement } from "react";', resolveDir: new URL("..", import.meta.url).pathname },
    bundle: true, write: false, format: "cjs", platform: "node", jsx: "automatic",
});
const module = { exports: {} };
new Function("module", "exports", "require", text)(module, module.exports, (await import("node:module")).createRequire(import.meta.url));
const { Standing, TaskBody, Inline, renderToStaticMarkup, createElement } = module.exports;

const state = (id, name) => ({ id, name });
const stage = (name, progress) => ({ id: 1, name, progress });
const said = (record) => renderToStaticMarkup(createElement(Standing, { record }));
const card = (record, more) => renderToStaticMarkup(createElement(TaskBody, { record: { name: "Build", users: [], tags: [], ...record }, t: (words) => words, ...more }));

test("a stage says how far it is and the status of the task", () => {
    const first = said({ stage: stage("Inbox", 0), state: state("01_in_progress", "In Progress") });
    assert.match(first, /class="uk-stage is-step" style="--uk-far:0"/, "the first stage has a colour too");
    assert.match(first, /<title>In Progress<\/title>.*Inbox/);
    const aside = said({ stage: stage("Later", false), state: state("04_waiting_normal", "Waiting") });
    assert.doesNotMatch(aside, /is-step|--uk-far/);
    assert.match(aside, /is-waiting.*<title>Waiting<\/title>.*Later/);
});

test("without a stage, only a status that is not the usual one shows", () => {
    assert.equal(said({ stage: false, state: state("01_in_progress", "In Progress") }), "");
    assert.match(said({ stage: false, state: state("1_done", "Done") }), /^<svg.*<title>Done<\/title>/);
    // What an older server or another model says.
    assert.equal(said({ stage: false }), "");
    assert.match(said({ stage: { id: 1, name: "Doing" } }), /^<span class="uk-stage ?"><span class="uk-stage-name">Doing/);
});

test("in a sentence, a space comes before where the record stands, and none when nothing follows its name", () => {
    const link = (record) => renderToStaticMarkup(createElement(Inline, { record: { name: "Build", ...record }, t: (words) => words }));
    const [open, done] = [state("01_in_progress", "In Progress"), state("1_done", "Done")];
    for (const record of [{ kind: "Sales Order" }, { state: open }, { state: state("another", "Another") }]) {
        assert.match(link(record), /<span class="uk-link">Build<\/span><\/span>$/);
    }
    assert.match(link({ stage: stage("Doing", 0.5), state: open }), /Build<\/span> <span class="uk-stage/);
    assert.match(link({ state: done }), /Build<\/span> <svg/);
});

test("a card says its status once: in its stage, or before its title in a column", () => {
    const done = { stage: stage("Shipped", 1), state: state("1_done", "Done") };
    for (const staged of [false, true]) {
        const html = card(done, { staged });
        assert.equal(html.split("<title>Done</title>").length, 2);
        assert.equal(html.includes("Shipped"), !staged);
    }
});
