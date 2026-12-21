import { expect, getFixture, test } from "@odoo/hoot";
import { animationFrame } from "@odoo/hoot-mock";
import { mountWithCleanup } from "@web/../tests/web_test_helpers";
import { defineMailModels } from "@mail/../tests/mail_test_helpers";
import { FieldDictation } from "@usl_voice/dictation";

defineMailModels();

// The feedback panel and Odoo popovers are fixed surfaces painted later in the page than the
// dictation. They sit at modal level + 1 and popover level: the microphone must stay on top
// of both, or it is drawn but unreachable, which is how a user reports it as missing.
for (const [name, zIndex] of [
    ["the active feedback chat window", 1056],
    ["a popover", 1070],
]) {
    test(`the microphone stays above ${name} painted after it`, async () => {
        await mountWithCleanup(FieldDictation, { noMainContainer: true });
        const surface = document.createElement("div");
        surface.style.cssText = `position:fixed;left:40px;top:20px;width:420px;height:300px;z-index:${zIndex};background:#fff`;
        const input = document.createElement("textarea");
        input.style.cssText = "margin-top:120px;width:400px;height:100px";
        surface.append(input);
        getFixture().append(surface); // after the dictation in the page, as the chat hub is
        try {
            input.focus();
            await animationFrame();
            await animationFrame();
            expect(".o-usl-dictation-mic").toHaveCount(1);
            const mic = document.querySelector(".o-usl-dictation-mic");
            const { left, top, width, height } = mic.getBoundingClientRect();
            const hit = document.elementFromPoint(left + width / 2, top + height / 2);
            expect(hit?.closest(".o-usl-dictation-mic")).toBe(mic);
        } finally {
            surface.remove();
        }
    });
}
