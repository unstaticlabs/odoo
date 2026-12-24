import assert from "node:assert/strict";
import { test } from "node:test";

import { recordLinks, together } from "../src/recordLinks.js";

const SITE = "https://odoo.example";
const TASK = `${SITE}/odoo/project.task/5`;
const links = (line) => recordLinks(line, (url) => url.startsWith(SITE) && /\/\d+$/.test(url));
const shown = (line) => links(line).map(({ from, to }) => line.slice(from, to));

test("a link alone on its line is not inside a text", () => {
    assert.deepEqual(links(`[Glass](${TASK})`), [{ from: 0, to: TASK.length + 9, url: TASK, name: "Glass", inline: false }]);
    assert.equal(links(`  ${TASK}  `)[0].inline, false);
    assert.equal(links(`See [Glass](${TASK}).`)[0].inline, true);
    assert.equal(links(`- [Glass](${TASK})`)[0].inline, true);
    assert.deepEqual(links(`[A](${TASK}) [B](${TASK})`).map((link) => link.inline), [true, true]);
});

test("an address alone leaves the signs of its sentence to the text", () => {
    assert.deepEqual(shown(`Look at ${TASK}, then (${TASK}).`), [TASK, TASK]);
    assert.deepEqual(shown(`**${TASK}**`), [TASK]);
    assert.deepEqual(shown(`<${TASK}>`), [`<${TASK}>`]);
});

test("a name may have brackets, and a link a title", () => {
    assert.equal(links(`[Glass [blue]](${TASK})`)[0].name, "Glass [blue]");
    assert.equal(links(`[Glass \\[blue\\]](${TASK})`)[0].name, "Glass [blue]");
    assert.equal(links(`[Glass](<${TASK}> "The task")`)[0].url, TASK);
});

test("code, images and other sites stay as they are", () => {
    for (const line of [`\`${TASK}\``, `\`\`[a](${TASK}) \` b\`\``, `![Glass](${TASK})`, "[Glass](https://other.example/odoo/project.task/5)", `[Settings](${SITE}/odoo/settings)`, "[[Glass]]"]) {
        assert.deepEqual(links(line), [], line);
    }
});

test("a long row of backticks is read at once", () => {
    const start = performance.now();
    assert.deepEqual(shown(`\`\` ${TASK} \` ${"`".repeat(30000)} ${TASK}`), [TASK, TASK]);
    assert.ok(performance.now() - start < 1000);
});

test("questions asked at the same time are one question", async () => {
    const asked = [];
    const read = together(async (urls) => {
        asked.push(urls);
        return new Map(urls.map((url) => [url, url === "c" ? null : url.toUpperCase()]));
    }, 1);
    assert.deepEqual(await Promise.all([read(["a", "b"]), read(["b", "c"])]), [["A", "B"], ["B", null]]);
    assert.deepEqual(asked, [["a", "b", "c"]]);
    assert.deepEqual(await read(["a"]), ["A"]);
    assert.equal(asked.length, 2);
});

test("a question without an answer fails for all who asked, and the next one is asked again", async () => {
    let away = true;
    const read = together(async (urls) => {
        if (away) {
            throw new Error("away");
        }
        return new Map(urls.map((url) => [url, 1]));
    }, 1);
    assert.deepEqual((await Promise.allSettled([read(["a"]), read(["b"])])).map((one) => one.status), ["rejected", "rejected"]);
    away = false;
    assert.deepEqual(await read(["a"]), [1]);
});
