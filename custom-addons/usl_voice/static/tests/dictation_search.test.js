import { expect, test } from "@odoo/hoot";
import { edit, press, queryAll, queryOne } from "@odoo/hoot-dom";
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

/** The buttons of the control panel that these controls overlap, even by one pixel. */
function coveredButtons() {
    const box = queryOne(".o-usl-dictation-controls").getBoundingClientRect();
    return queryAll(".o_control_panel button")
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

test("a recording started in a search box shows its controls below the box", async () => {
    const dictation = await mountList();
    dictation.setMode("starting");
    await settle();
    const search = queryOne(".o_searchview").getBoundingClientRect();
    expect(queryOne(".o-usl-dictation-pill").getBoundingClientRect().top).not.toBeLessThan(search.bottom);
    expect(coveredButtons()).toEqual([]);
});

test("a query that fills the search box is not hidden by the microphone", async () => {
    const dictation = await mountList();
    await edit("copper kettle with a long wooden handle ".repeat(8), { confirm: false });
    dictation.state.typing = false; // the pause after which the microphone comes back
    dictation.position();
    await settle();
    const search = queryOne(".o_searchview").getBoundingClientRect();
    const micTop = () => queryOne(".o-usl-dictation-mic").getBoundingClientRect().top;
    expect(micTop()).not.toBeLessThan(search.bottom);
    expect(coveredButtons()).toEqual([]);

    // Home shows the start of the query: its text still fills the box.
    const input = queryOne(".o_searchview_input");
    await press("Home");
    input.setSelectionRange(0, 0); // what the browser does for a real key press
    input.scrollLeft = 0;
    dictation.position();
    await settle();
    expect(input.selectionEnd).toBe(0);
    expect(micTop()).not.toBeLessThan(search.bottom);

    // A short query leaves room again.
    await edit("kettle", { confirm: false });
    dictation.state.typing = false;
    dictation.position();
    await settle();
    expect(micTop()).toBeLessThan(search.bottom);
});
