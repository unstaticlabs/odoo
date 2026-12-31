import assert from "node:assert/strict";
import { test } from "node:test";

import { fitted, fromHtml } from "../src/note/paste.js";

test("formatted text becomes Markdown", () => {
    assert.equal(fromHtml("<h2>Verre</h2><p>Du <b>gras</b>, <i>penché</i>, <s>barré</s>, <mark>vu</mark> et <a href='https://example.org/a'>un lien</a>.</p>"), "## Verre\n\nDu **gras**, *penché*, ~~barré~~, ==vu== et [un lien](https://example.org/a).");
    assert.equal(fromHtml("<ul><li>un<ul><li>deux</li></ul></li><li><p>trois</p></li></ul>"), "- un\n  - deux\n- trois");
    assert.equal(fromHtml("<ol start='3'><li>a</li><li>b</li></ol>"), "3. a\n4. b");
    assert.equal(fromHtml("<ul><li><input type='checkbox' checked> fait</li></ul>"), "- [x] fait");
    assert.equal(fromHtml("<table><tr><th>a</th><th>b</th></tr><tr><td>1</td><td>2 | 3</td></tr></table>").replace(/ +/g, " "), "| a | b |\n| --- | --- |\n| 1 | 2 \\| 3 |");
    assert.equal(fromHtml("<pre><code>a &lt; b\n  c</code></pre>"), "```\na < b\n  c\n```");
    assert.equal(fromHtml("<blockquote><p>cité</p></blockquote>"), "> cité");
});

test("what has no format, or is not safe, stays out", () => {
    assert.equal(fromHtml(""), null);
    assert.equal(fromHtml("<meta charset='utf-8'><div style='font-family: Menlo'><span style='color:red'>const a_b = 1;</span></div>"), null);
    assert.equal(fromHtml("<b style=\"font-weight:normal;\"><span style=\"font-weight:400\">simple</span></b>"), null);
    assert.equal(fromHtml("<b style=\"font-weight:normal;\"><p><span style=\"font-weight:700\">Titre </span><span>suite</span></p></b>"), "**Titre** suite");
    assert.equal(fromHtml("<p>a <a href='javascript:alert(1)'>b</a> <img src='data:image/png;base64,AAAA'></p><script>x()</script><p><em>c</em></p>"), "a b\n\n*c*");
});

test("pasted blocks start on their own line, and stay in their quote or list", () => {
    assert.deepEqual(fitted("un mot ", " ici", "**gras**"), { back: 0, text: "**gras**" });
    assert.deepEqual(fitted("un mot", " ici", "- a\n- b"), { back: 0, text: "\n\n- a\n- b\n\n" });
    assert.deepEqual(fitted("", "", "# T"), { back: 0, text: "# T" });
    assert.deepEqual(fitted("- ", "", "- a\n- b"), { back: 2, text: "- a\n- b" });
    assert.deepEqual(fitted("- ", "", "a"), { back: 0, text: "a" });
    assert.deepEqual(fitted("> ", "", "a\n\nb"), { back: 0, text: "a\n> \n> b" });
});
