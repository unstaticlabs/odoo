import { defineMailModels } from "@mail/../tests/mail_test_helpers";
import { expect, test } from "@odoo/hoot";
import { Deferred, press, queryOne, waitFor, waitForNone } from "@odoo/hoot-dom";
import { animationFrame } from "@odoo/hoot-mock";
import {
    contains,
    defineModels,
    fields,
    getService,
    makeServerError,
    models,
    mountWithCleanup,
    onRpc,
} from "@web/../tests/web_test_helpers";
import { MainComponentsContainer } from "@web/core/main_components_container";

import { RecordDialog } from "@usl_knowledge/record_dialog/record_dialog";

class Plan extends models.Model {
    name = fields.Char();
    notes = fields.Text();

    _records = [{ id: 1, name: "Visit", notes: "" }];
    _views = { form: `<form><field name="name"/><field name="notes"/></form>` };
}

defineMailModels();
defineModels([Plan]);

const DIALOG = ".o_dialog .o_form_view";

async function open() {
    await mountWithCleanup(MainComponentsContainer);
    getService("dialog").add(RecordDialog, { resModel: "plan", resId: 1, title: "Visit" });
    await waitFor(DIALOG);
}

async function openAndType() {
    await open();
    // Still in the field: nothing was confirmed with Enter or Tab.
    await contains("[name=name] input").edit("Visit the studio", { confirm: false });
}

const ways = {
    Escape: () => press("escape"),
    // An arrow on a phone.
    "the cross": () => contains(".o_dialog .modal-header :is(.btn-close, .oi-arrow-left)").click(),
};

for (const [way, close] of Object.entries(ways)) {
    test(`${way} saves what was typed`, async () => {
        onRpc("plan", "web_save", ({ args }) => expect.step(args[1]));
        await openAndType();
        await close();
        await waitForNone(DIALOG);
        expect.verifySteps([{ name: "Visit the studio" }]);
    });

    test(`${way} keeps the record open when Odoo refuses it`, async () => {
        onRpc("plan", "web_save", () => {
            throw makeServerError({ message: "Not this name" });
        });
        expect.errors(1);
        await openAndType();
        await close();
        await waitFor(".o_error_dialog:contains(Not this name)");
        expect.verifyErrors(["Not this name"]);
        expect(DIALOG).toHaveCount(1);
        expect(queryOne("[name=name] input").value).toBe("Visit the studio");
    });
}

test("a record nobody changed closes without a save", async () => {
    onRpc("plan", "web_save", () => expect.step("save"));
    await open();
    await press("escape");
    await waitForNone(DIALOG);
    expect.verifySteps([]);
});

test("discarding drops what was typed", async () => {
    onRpc("plan", "web_save", () => expect.step("save"));
    await openAndType();
    await contains(".o_dialog .o_form_button_cancel").click();
    await waitForNone(DIALOG);
    expect.verifySteps([]);
});

test("the discard button of the form itself drops what was typed", async () => {
    Plan._views.form = `<form><field name="name"/><footer><button special="cancel" string="Discard"/></footer></form>`;
    onRpc("plan", "web_save", () => expect.step("save"));
    await openAndType();
    await contains(".o_dialog button:contains(Discard)").click();
    await waitForNone(DIALOG);
    expect.verifySteps([]);
});

test("discarding does not wait for a save under way", async () => {
    Plan._views.form = `<form><field name="name"/><footer><button special="cancel" string="Discard"/></footer></form>`;
    const answer = new Deferred();
    onRpc("plan", "web_save", () => answer);
    await openAndType();
    await press("escape");
    await animationFrame();
    queryOne(".o_dialog button:contains(Discard)").click();
    await waitForNone(DIALOG);
    answer.resolve([{ id: 1, name: "Visit the studio" }]);
    await animationFrame();
    expect(DIALOG).toHaveCount(0);
});
