import { after, expect, getFixture, test } from "@odoo/hoot";
import { queryOne } from "@odoo/hoot-dom";
import { animationFrame } from "@odoo/hoot-mock";
import { Component, xml } from "@odoo/owl";
import { getService, mountWithCleanup, patchWithCleanup } from "@web/../tests/web_test_helpers";
import { defineMailModels } from "@mail/../tests/mail_test_helpers";
import { Dialog } from "@web/core/dialog/dialog";
import { MainComponentsContainer } from "@web/core/main_components_container";
import { FieldDictation } from "@usl_voice/dictation";

defineMailModels();

/** What a click at the centre of this element reaches: drawn but covered is unreachable. */
function hitAtCentre(element) {
    const { left, top, width, height } = element.getBoundingClientRect();
    return document.elementFromPoint(left + width / 2, top + height / 2);
}

async function settle() {
    await animationFrame();
    await animationFrame();
}

/** The page's own main components: the dictation, Odoo's overlays and its wait overlay. */
async function mountPage() {
    let dictation;
    patchWithCleanup(FieldDictation.prototype, {
        setup() {
            super.setup();
            dictation = this;
        },
    });
    await mountWithCleanup(MainComponentsContainer, { noMainContainer: true });
    return dictation;
}

class NoteDialog extends Component {
    static template = xml`<Dialog title="'Note'"><textarea class="o-test-note" rows="3"/></Dialog>`;
    static components = { Dialog };
    static props = ["*"];
}

class NotePopover extends Component {
    static template = xml`<textarea class="o-test-note m-2" rows="3"/>`;
    static props = ["*"];
}

// The active feedback window is a chat window that usl_feedback lifts to $zindex-modal + 1, and
// the chat hub is painted after the dictation: at an equal level it covered the microphone, which
// is how a user reported it as missing. usl_voice does not depend on usl_feedback, so the window
// is reproduced by its level and its place in the page.
test("the microphone stays above the active feedback window painted after it", async () => {
    await mountWithCleanup(FieldDictation, { noMainContainer: true });
    const surface = document.createElement("div");
    surface.style.cssText = "position:fixed;left:40px;top:20px;width:420px;height:300px;z-index:1056;background:#fff";
    const input = document.createElement("textarea");
    input.style.cssText = "margin-top:120px;width:400px;height:100px";
    surface.append(input);
    getFixture().append(surface); // after the dictation in the page, as the chat hub is
    after(() => surface.remove());
    input.focus();
    await settle();
    const mic = queryOne(".o-usl-dictation-mic");
    expect(hitAtCentre(mic)?.closest(".o-usl-dictation-mic")).toBe(mic);
});

test("the microphone stays above a field in an Odoo dialog", async () => {
    await mountPage();
    getService("dialog").add(NoteDialog);
    await settle();
    queryOne(".modal .o-test-note").focus();
    await settle();
    const mic = queryOne(".o-usl-dictation-mic");
    expect(hitAtCentre(mic)?.closest(".o-usl-dictation-mic")).toBe(mic);
});

test("the microphone stays above a field in an Odoo popover", async () => {
    await mountPage();
    const anchor = document.createElement("button");
    anchor.textContent = "Mark done";
    anchor.style.cssText = "position:fixed;left:60px;top:200px";
    getFixture().append(anchor);
    after(() => anchor.remove());
    getService("popover").add(anchor, NotePopover);
    await settle();
    queryOne(".o_popover .o-test-note").focus();
    await settle();
    const mic = queryOne(".o-usl-dictation-mic");
    expect(hitAtCentre(mic)?.closest(".o-usl-dictation-mic")).toBe(mic);
});

// Odoo dims and blocks the whole page while a report downloads or a button runs: the dictation
// is part of that page, so it is dimmed and out of reach too, and back once the page is released.
test("Odoo's page-wide wait overlay covers the dictation until the page is released", async () => {
    const dictation = await mountPage();
    const input = document.createElement("textarea");
    input.style.cssText = "position:fixed;left:50px;top:300px;width:300px;height:80px";
    getFixture().append(input);
    after(() => input.remove());
    input.focus();
    await settle();
    const ui = getService("ui");
    ui.block();
    try {
        await settle();
        const overlay = queryOne(".o_blockUI");
        expect(hitAtCentre(queryOne(".o-usl-dictation-mic"))?.closest(".o_blockUI")).toBe(overlay);
        // A recording waiting for Retry: the panel waits under the overlay as well.
        dictation.pendingAudio = new File(["synthetic"], "voice.mp3");
        dictation.setMode("retry");
        await settle();
        expect(hitAtCentre(queryOne(".o-usl-recovered"))?.closest(".o_blockUI")).toBe(overlay);
    } finally {
        ui.unblock();
    }
    await settle();
    const panel = queryOne(".o-usl-recovered");
    expect(hitAtCentre(panel)?.closest(".o-usl-recovered")).toBe(panel);
});

/** Whether a tap anywhere along the element, at its start, middle and end, reaches it. */
function reachableAlong(element) {
    const { left, top, width, height } = element.getBoundingClientRect();
    return [0.1, 0.5, 0.9].every((at) => element.contains(document.elementFromPoint(left + width * at, top + height / 2)));
}

// A chat window ends with its own bar: Send in the feedback window, the composer in a chat. A
// panel about a recording, or its folded count, must leave that bar usable, whether the window is
// docked on a computer or fills a phone's screen.
test("the recovery panel and its folded count leave an open chat window's bar usable", async () => {
    const dictation = await mountPage();
    const chatWindow = document.createElement("div");
    chatWindow.className = "o-mail-ChatWindow d-flex flex-column justify-content-end bg-view";
    chatWindow.style.cssText = "position:fixed;left:0;right:0;bottom:0;width:auto;height:320px;z-index:1056";
    const bar = document.createElement("footer");
    bar.className = "border-top p-3";
    const send = document.createElement("button");
    send.className = "btn btn-primary w-100";
    send.textContent = "Send feedback";
    bar.append(send);
    chatWindow.append(bar);
    getFixture().append(chatWindow); // after the dictation in the page, as the chat hub is
    after(() => chatWindow.remove());

    dictation.pendingAudio = new File(["synthetic"], "voice.mp3");
    dictation.setMode("retry");
    await settle();
    const panel = queryOne(".o-usl-recovered");
    expect(hitAtCentre(panel)?.closest(".o-usl-recovered")).toBe(panel);
    expect(reachableAlong(send)).toBe(true);

    dictation.reset();
    await dictation.loadStored(); // the read started on mount must not overwrite the list below
    dictation.state.stored = [{ id: "kept", kind: "dictation", blob: new Blob(["synthetic"]), createdAt: Date.now() }];
    dictation.state.collapsed = true;
    await settle();
    const count = queryOne(".o-usl-stored-pill");
    expect(hitAtCentre(count)?.closest(".o-usl-stored-pill")).toBe(count);
    expect(reachableAlong(send)).toBe(true);
});

test("the microphone follows a field that a sliding window moved without scroll or resize", async () => {
    await mountWithCleanup(FieldDictation, { noMainContainer: true });
    const input = document.createElement("textarea");
    input.style.cssText = "position:fixed;left:50px;top:300px;width:300px;height:80px";
    getFixture().append(input);
    try {
        input.focus();
        await animationFrame();
        await animationFrame();
        const was = document.querySelector(".o-usl-dictation-mic").getBoundingClientRect().top;
        input.style.top = "500px";
        input.dispatchEvent(new Event("transitionend", { bubbles: true }));
        await animationFrame();
        await animationFrame();
        const now = document.querySelector(".o-usl-dictation-mic").getBoundingClientRect().top;
        expect(Math.round(now - was)).toBe(200);
    } finally {
        input.remove();
    }
});
