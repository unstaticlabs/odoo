import { expect, test } from "@odoo/hoot";
import { edit, queryAll, queryOne } from "@odoo/hoot-dom";
import { animationFrame } from "@odoo/hoot-mock";
import { contains, defineModels, fields, models, mountView, patchWithCleanup } from "@web/../tests/web_test_helpers";
import { defineMailModels } from "@mail/../tests/mail_test_helpers";
import { FieldDictation } from "@usl_voice/dictation";

class Kettle extends models.Model {
    _name = "voice.kettle";
    name = fields.Char();
    _records = [{ id: 1, name: "Copper kettle" }];
}

defineMailModels();
defineModels([Kettle]);

async function settle() {
    await animationFrame();
    await animationFrame();
    await animationFrame();
}

/** A real list with its control panel: the New button, the search box and its menu. */
async function mountList() {
    let dictation;
    patchWithCleanup(FieldDictation.prototype, {
        setup() {
            super.setup();
            dictation = this;
        },
    });
    await mountView({
        type: "list",
        resModel: "voice.kettle",
        arch: `<list><field name="name"/></list>`,
        searchViewArch: `<search><field name="name"/></search>`,
    });
    if (!document.querySelector(".o_searchview_input")) {
        await contains(".o_control_panel_navigation .fa-search").click(); // folded on a phone
    }
    document.activeElement.blur(); // a list focuses its search box by itself on a computer
    queryOne(".o_searchview_input").focus();
    await settle();
    return dictation;
}

/** The buttons and the search suggestions that these controls overlap, even by one pixel. */
function coveredButtons() {
    const box = queryOne(".o-usl-dictation-controls").getBoundingClientRect();
    return queryAll(".o_control_panel button, .o_searchview_autocomplete .o-dropdown-item")
        .filter((button) => {
            const rect = button.getBoundingClientRect();
            return rect.width && rect.height && rect.left < box.right - 0.5 && rect.right > box.left + 0.5 &&
                rect.top < box.bottom - 0.5 && rect.bottom > box.top + 0.5;
        })
        .map((button) => button.className);
}

test("the microphone of a search box stays in the box and covers no button", async () => {
    await mountList();
    const mic = queryOne(".o-usl-dictation-mic").getBoundingClientRect();
    const search = queryOne(".o_searchview").getBoundingClientRect();
    expect(coveredButtons()).toEqual([]);
    expect(Math.abs((mic.top + mic.bottom) / 2 - (search.top + search.bottom) / 2)).toBeLessThan(2);
    expect(mic.right).not.toBeGreaterThan(search.right);
    const hit = document.elementFromPoint((mic.left + mic.right) / 2, (mic.top + mic.bottom) / 2);
    expect(hit?.closest(".o-usl-dictation-mic")).toBe(queryOne(".o-usl-dictation-mic"));
});

/** The controls are in the box, in the room that it keeps free of text, and cover nothing. */
function expectInTheFreeRoom(selector) {
    const input = queryOne(".o_searchview_input");
    const box = input.getBoundingClientRect();
    const rect = queryOne(selector).getBoundingClientRect();
    const room = parseFloat(getComputedStyle(input).paddingRight);
    expect(rect.left).not.toBeLessThan(box.right - room);
    expect(rect.right).not.toBeGreaterThan(box.right + 0.5);
    expect(Math.abs((rect.top + rect.bottom) / 2 - (box.top + box.bottom) / 2)).toBeLessThan(2);
    expect(coveredButtons()).toEqual([]);
}

const LONG = "copper kettle with a long wooden handle and a matching lid and spout ".repeat(4);

for (const query of ["kettle", LONG]) {
    const size = query === LONG ? "long" : "short";
    test(`with a ${size} query, the microphone covers no text and no suggestion`, async () => {
        const dictation = await mountList();
        await edit(query, { confirm: false });
        await settle();
        expect(queryAll(".o_searchview_autocomplete .o-dropdown-item").length).toBeGreaterThan(0);
        dictation.state.typing = false; // the pause after which the microphone comes back
        const input = queryOne(".o_searchview_input");
        for (const caret of [query.length, 0, 3]) {
            input.setSelectionRange(caret, caret); // the End and Home keys, and a click in the text
            dictation.position();
            await settle();
            expectInTheFreeRoom(".o-usl-dictation-mic");
        }
    });

    test(`with a ${size} query, the recording controls cover no text and no suggestion`, async () => {
        const dictation = await mountList();
        await edit(query, { confirm: false });
        await settle();
        for (const mode of ["starting", "processing"]) {
            dictation.setMode(mode);
            await settle();
            expect(queryAll(".o_searchview_autocomplete .o-dropdown-item").length).toBeGreaterThan(0);
            expectInTheFreeRoom(".o-usl-dictation-pill");
        }
    });
}
