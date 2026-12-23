import {
    click,
    contains,
    defineMailModels,
    insertText,
    start,
    startServer,
} from "@mail/../tests/mail_test_helpers";
import { Component, xml } from "@odoo/owl";
import { expect, test } from "@odoo/hoot";
import { Deferred, press, tick } from "@odoo/hoot-dom";
import { defineModels, fields, makeServerError, models, mountWithCleanup, onRpc } from "@web/../tests/web_test_helpers";

import { COMMENT, Discussion, useDiscussion } from "@usl_knowledge/canvas_action/discussion";

class Comment extends models.Model {
    _name = COMMENT;

    name = fields.Char();
    message_ids = fields.One2many({ relation: "mail.message" });
}

defineMailModels();
defineModels([Comment]);

const TEXT = ".o_usl_discussion .o-mail-Composer-input";

async function open() {
    const pyEnv = await startServer();
    const [id, other] = pyEnv[COMMENT].create([{ name: "Cover photo" }, { name: "Title" }]);
    onRpc(COMMENT, "discard", ({ args }) => !expect.step(`discard ${args[0]}`));
    await start();
    let discussion;
    class Page extends Component {
        static components = { Discussion };
        static props = [];
        static template = xml`<Discussion t-if="this.discussion.state.shown" t-key="this.discussion.state.shown.key" t-props="this.discussion.state.shown.props"/>`;

        setup() {
            this.discussion = discussion = useDiscussion();
        }
    }
    await mountWithCleanup(Page);
    const show = (which = id, name = "Cover photo", isNew = true) => discussion.show({ model: COMMENT, id: which, name, done: false, isNew });
    show().then(() => expect.step("left"));
    await contains(TEXT);
    return { id, other, show };
}

const cross = () => click(".o_usl_discussion .btn-close");

test("a comment left empty goes away", async () => {
    const { id } = await open();
    await cross();
    await expect.waitForSteps([`discard ${id}`, "left"]);
    await contains(".o_usl_discussion", { count: 0 });
});

test("an empty comment opened from its pin stays: its text may wait on another device", async () => {
    const { id, other, show } = await open();
    show(other, "Title", false);
    await expect.waitForSteps([`discard ${id}`, "left"]);
    await contains(".o_usl_discussion strong", { text: "Title" });
    await cross();
    await contains(".o_usl_discussion", { count: 0 });
    expect.verifySteps([]);
});

test("closing without a connection says nothing", async () => {
    await open();
    onRpc(COMMENT, "discard", () => {
        throw makeServerError({ message: "Away" });
    });
    await cross();
    await expect.waitForSteps(["left"]);
    await contains(".o_usl_discussion", { count: 0 });
});

test("a comment being written stays, and so does its text", async () => {
    const { show } = await open();
    await insertText(TEXT, "The one of the harbour?");
    await cross();
    await expect.waitForSteps(["left"]);
    show();
    await contains(TEXT, { value: "The one of the harbour?" });
});

test("a comment on its way to Odoo stays", async () => {
    const sent = new Deferred();
    onRpc("/mail/message/post", () => {
        expect.step("post");
        return sent;
    });
    await open();
    await insertText(TEXT, "The one of the harbour?");
    await click(".o_usl_discussion .o-mail-Composer button:enabled:text(Send)");
    await expect.waitForSteps(["post"]);
    await cross();
    await expect.waitForSteps(["left"]);
    sent.resolve();
});

test("its own pin, clicked again, changes nothing", async () => {
    const { show } = await open();
    await insertText(TEXT, "The one");
    show();
    await tick();
    await contains(TEXT, { value: "The one" });
    expect.verifySteps([]);
});

test("another pin takes its place", async () => {
    const { id, other, show } = await open();
    show(other, "Title");
    await expect.waitForSteps([`discard ${id}`, "left"]);
    await contains(".o_usl_discussion strong", { text: "Title" });
    await press("escape");
    await expect.waitForSteps([`discard ${other}`]);
});

test("Escape closes the list of people first, also while it is searched", async () => {
    onRpc("res.partner", "get_mention_suggestions", () => {
        expect.step("search");
        return new Deferred();
    });
    await open();
    await insertText(TEXT, "@nobody");
    await expect.waitForSteps(["search"]);
    await press("escape");
    await tick();
    expect.verifySteps([]);
    await contains(TEXT, { value: "@nobody" });
    await press("escape");
    await expect.waitForSteps(["left"]);
});
