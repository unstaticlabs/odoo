import { expect, test } from "@odoo/hoot";
import { press, queryOne, setInputFiles, waitFor, waitForNone } from "@odoo/hoot-dom";
import { animationFrame } from "@odoo/hoot-mock";
import { Component, xml } from "@odoo/owl";
import { defineMailModels } from "@mail/../tests/mail_test_helpers";
import {
    contains,
    getService,
    mountWithCleanup,
    onRpc,
    patchWithCleanup,
} from "@web/../tests/web_test_helpers";

import { WebClient } from "@web/webclient/webclient";
import { ConfirmationDialog } from "@web/core/confirmation_dialog/confirmation_dialog";
import { browser } from "@web/core/browser/browser";
import { Deferred } from "@web/core/utils/concurrency";
import {
    FeedbackPanel,
    FeedbackComposer,
    feedbackPageContext,
    pageContextNotice,
} from "../src/js/feedback_messaging_menu";
import {
    feedbackChatWindowService,
    FeedbackChatWindowService,
} from "../src/js/feedback_chat_window";
import {
    captureFeedbackPagePreview,
    isFeedbackPreviewNodeAllowed,
    MAX_PAGE_PREVIEW_BYTES,
} from "../src/js/feedback_page_preview";
import {
    cloneScrollPosition,
    isSafeCaptureResourceUrl,
} from "../src/lib/html_to_image";

defineMailModels();

class TestChatter extends Component {
    static template = xml`
        <div class="o-test-FeedbackChatter" t-att-data-composer="props.composer ? 'enabled' : 'disabled'" t-att-data-placeholder="props.placeholder">
            <span t-if="['queued', 'processing'].includes(props.agentState)" class="o-test-AgentActivity" t-out="props.agentActivity"/>
            <div t-if="props.agentState === 'error'" class="o-test-AgentError">Your feedback is saved.<button t-on-click="props.onRetry">Try again</button></div>
            <div t-if="!props.task.withdrawn and props.agentState === 'ready'" class="o-usl-FeedbackPanel-readyBar">
                <article class="o-usl-FeedbackPanel-draftCard">
                    <span>Draft ready</span><span t-out="props.task.category"/>
                    <h3 t-out="props.task.name"/><p t-out="props.task.description_text"/>
                    <button t-on-click="() => props.onOpenTask()">Review full draft</button>
                    <button t-on-click="() => props.onOpenTask()">Edit draft</button>
                    <button t-on-click="props.onConfirm">Send feedback</button>
                </article>
            </div>
            <div t-if="!props.task.withdrawn and props.agentState === 'triaged'" class="o-usl-FeedbackPanel-sentBar">With the product team</div>
            <div t-if="props.task.withdrawn" class="o-usl-FeedbackPanel-withdrawnBar">Feedback withdrawn</div>
        </div>`;
    static props = [
        "agentActivity",
        "agentState",
        "busy",
        "composer",
        "onConfirm",
        "onMessagePosted",
        "onOpenTask",
        "onRetry",
        "placeholder",
        "task",
        "threadModel",
        "threadId",
    ];
}

function feedbackTask(values = {}) {
    return {
        id: 71,
        name: "Clarify the reload status",
        description_text: "After reload, the next action is unclear.",
        category: "UX",
        priority: "2",
        stage: "Inbox",
        agent_state: "waiting",
        agent_error: false,
        reporter_id: 4,
        is_reporter: true,
        can_manage: false,
        withdrawn: false,
        can_withdraw: true,
        screenshot_attachment_id: false,
        screenshot_name: false,
        related_feedback: [],
        ...values,
    };
}

function mockFeedbackStart(recent = []) {
    onRpc("usl.feedback.submission", "feedback_start", () => ({
        draft_id: 41,
        context_available: true,
        include_page_context: true,
        assistant_mode: "gemini",
        recent,
    }));
}

async function mountFeedbackPanel(props = {}, waitForDraft = true) {
    patchWithCleanup(FeedbackPanel.components, { FeedbackChatter: TestChatter });
    const component = await mountWithCleanup(FeedbackPanel, {
        props: {
            close() {},
            pageContext: { action_id: 7, model: "project.task", res_id: 9 },
            screenshot: false,
            captureState: "idle",
            ...props,
        },
    });
    await waitFor("#usl_feedback_message");
    if (waitForDraft) {
        await waitFor("#usl_feedback_files:enabled");
    }
    return component;
}

test("page context is typed and excludes browser location state", () => {
    patchWithCleanup(browser, {
        visualViewport: { width: 1439.6, height: 899.5 },
    });
    const context = feedbackPageContext({
        action: { id: 42 },
        props: {
            actionId: 99,
            resModel: "project.task",
            resId: 17,
            query: "token=secret",
        },
    });
    expect(context).toEqual({
        action_id: 42,
        model: "project.task",
        res_id: 17,
        settings_section: false,
        viewport_width: 1440,
        viewport_height: 900,
    });
    expect(JSON.stringify(context)).not.toMatch(/location|query|token|fragment|hash/i);
});

test.tags("mobile");
test("narrow screens keep safe empty context defaults", () => {
    patchWithCleanup(browser, { visualViewport: { width: 390, height: 844 } });
    expect(feedbackPageContext(undefined)).toEqual({
        action_id: false,
        model: false,
        res_id: false,
        settings_section: false,
        viewport_width: 390,
        viewport_height: 844,
    });
});

test("settings context keeps only the native selected app key", () => {
    const root = document.createElement("main");
    root.innerHTML = `
        <div class="o_action_manager">
            <div class="o_setting_container">
                <div class="settings_tab">
                    <a class="tab selected" data-key="general_settings">General Settings</a>
                </div>
            </div>
        </div>`;
    const context = feedbackPageContext(
        {
            action: { id: 88 },
            props: {
                context: { module: "inventory" },
                resModel: "res.config.settings",
                resId: 271,
            },
        },
        { width: 1374, height: 728 },
        root
    );
    expect(context).toEqual({
        action_id: 88,
        model: "res.config.settings",
        res_id: 271,
        settings_section: "general_settings",
        viewport_width: 1374,
        viewport_height: 728,
    });
    root.querySelector(".tab").dataset.key = "token=secret";
    expect(
        feedbackPageContext(
            { props: { resModel: "res.config.settings" } },
            { width: 390, height: 844 },
            root
        ).settings_section
    ).toBe(false);
});

test("page context notices distinguish access failures from temporary records", () => {
    expect(Boolean(pageContextNotice("access_denied"))).toBe(true);
    expect(Boolean(pageContextNotice("unavailable"))).toBe(true);
    expect(pageContextNotice("temporary")).toBe(false);
    expect(pageContextNotice(false)).toBe(false);
});

test("page preview keeps Odoo and excludes messaging, alerts, and private fields", () => {
    for (const selector of [
        ".o-mail-ChatHub",
        ".o-mail-MessagingMenu",
        ".o_notification_manager",
        ".o-usl-FeedbackButton",
        "[data-usl-feedback-private]",
        "input[type='password']",
    ]) {
        const node = document.createElement(selector.startsWith("input") ? "input" : "div");
        if (selector.startsWith(".")) {
            node.className = selector.slice(1);
        } else if (selector === "[data-usl-feedback-private]") {
            node.dataset.uslFeedbackPrivate = "";
        } else {
            node.type = "password";
        }
        expect(isFeedbackPreviewNodeAllowed(node)).toBe(false);
    }
    expect(isFeedbackPreviewNodeAllowed(document.createElement("main"))).toBe(true);
});

test("page preview rejects external resources and preserves visible scroll offsets", () => {
    expect(isSafeCaptureResourceUrl("/web/image/1")).toBe(true);
    expect(isSafeCaptureResourceUrl("data:image/png;base64,AA==")).toBe(true);
    expect(isSafeCaptureResourceUrl("https://example.com/private.png")).toBe(false);

    const source = document.createElement("div");
    const clone = document.createElement("div");
    clone.appendChild(document.createElement("section"));
    Object.defineProperties(source, {
        scrollLeft: { value: 12 },
        scrollTop: { value: 48 },
    });
    cloneScrollPosition(source, clone);
    expect(clone.style.overflow).toBe("hidden");
    expect(clone.firstElementChild.style.transform).toBe("translate(-12px, -48px)");
});

test("page preview renders the Odoo viewport, compresses locally, and releases once", async () => {
    patchWithCleanup(browser, { innerHeight: 1440, innerWidth: 2560 });
    const root = document.createElement("main");
    Object.defineProperties(root, {
        clientWidth: { value: 50000 },
        clientHeight: { value: 20000 },
    });
    root.className = "o_web_client";
    const qualities = [];
    const canvas = {
        height: 1080,
        width: 1920,
        toBlob(callback, mimetype, quality) {
            qualities.push(quality);
            callback({ size: quality > 0.5 ? MAX_PAGE_PREVIEW_BYTES + 1 : 1024, type: mimetype });
        },
    };
    const revoked = [];
    const preview = await captureFeedbackPagePreview({
        root,
        render: async (target, options) => {
            expect(target).toBe(root);
            expect(options.canvasWidth).toBe(1920);
            expect(options.canvasHeight).toBe(1080);
            expect(options.width).toBe(2560);
            expect(options.height).toBe(1440);
            expect(options.includeQueryParams).toBe(false);
            return canvas;
        },
        urlApi: {
            createObjectURL: () => "blob:feedback-preview",
            revokeObjectURL: (url) => revoked.push(url),
        },
        now: () => new Date("2026-09-01T10:11:12Z"),
    });
    expect(preview.previewUrl).toBe("blob:feedback-preview");
    expect(preview.name).toBe("odoo-feedback-2026-09-01T10-11-12.000Z.jpg");
    expect(preview.width).toBe(1920);
    expect(preview.height).toBe(1080);
    expect(qualities.length).toBeGreaterThan(1);
    preview.release();
    preview.release();
    expect(revoked).toEqual(["blob:feedback-preview"]);
});

test("feedback chat window preserves folds and releases cancelled, late, or closed previews", () => {
    let folded = false;
    const opened = [];
    const nativeWindow = {
        fold() {
            folded = true;
            opened.pop();
        },
    };
    opened.push(nativeWindow);
    const store = {
        chatHub: {
            opened,
            maxOpened: 1,
        },
    };
    const service = new FeedbackChatWindowService(
        { bus: { trigger() {} } },
        { "mail.store": store }
    );
    const captureId = service.beginCapture({ action_id: 7 });
    expect(folded).toBe(true);
    expect(service.mode).toBe("open");
    expect(service.captureState).toBe("preparing");

    let released = 0;
    service.completeCapture(captureId, {
        name: "screen.jpg",
        release: () => released++,
    });
    expect(service.captureState).toBe("ready");
    expect(service.screenshot.name).toBe("screen.jpg");

    service.cancelCapture();
    expect(service.captureState).toBe("idle");
    expect(service.screenshot).toBe(false);
    expect(released).toBe(1);
    service.completeCapture(captureId, { release: () => released++ });
    expect(released).toBe(2);

    const nextCaptureId = service.beginCapture({ action_id: 7 });
    service.completeCapture(nextCaptureId, {
        name: "screen.jpg",
        release: () => released++,
    });
    service.fold();
    service.open();
    expect(service.mode).toBe("open");
    expect(service.pageContext.action_id).toBe(7);

    service.close();
    expect(service.mode).toBe("closed");
    expect(service.pageContext).toBe(false);
    expect(service.screenshot).toBe(false);
    expect(released).toBe(3);

    service.completeCapture(nextCaptureId, { release: () => released++ });
    expect(released).toBe(4);
});

test("browser back cancels the local page preview and any late result", () => {
    const service = feedbackChatWindowService.start(
        { bus: { trigger() {}, addEventListener() {} } },
        { "mail.store": { chatHub: { opened: [], maxOpened: 1 } }, command: { add() {} } }
    );
    const captureId = service.beginCapture({ action_id: 7 });
    let released = 0;
    service.completeCapture(captureId, { release: () => released++ });
    window.dispatchEvent(new PopStateEvent("popstate"));
    expect(service.screenshot).toBe(false);
    expect(service.captureState).toBe("idle");
    expect(released).toBe(1);

    service.completeCapture(captureId, { release: () => released++ });
    expect(released).toBe(2);
});

test("draft keeps its default-selected page preview local until send", async () => {
    onRpc("usl.feedback.submission", "feedback_start", () => {
        expect.step("start");
        return {
            draft_id: 41,
            context_available: true,
            include_page_context: true,
            assistant_mode: "gemini",
            recent: [],
        };
    });
    onRpc("usl.feedback.submission", "feedback_add_attachment", ({ args }) => {
        expect(args.slice(1)).toEqual([
            "screen.jpg",
            "image/jpeg",
            "c2NyZWVuc2hvdA==",
            true,
        ]);
        expect(args.at(-1)).toBe(true);
        expect.step("upload screenshot");
        return { id: 73, name: "screen.jpg", mimetype: "image/jpeg" };
    });
    onRpc("usl.feedback.submission", "feedback_submit_initial", () => {
        expect.step("submit");
        return feedbackTask();
    });
    onRpc("project.task", "feedback_poll_agent", () => feedbackTask());
    await mountFeedbackPanel({
        clearScreenshot: () => expect.step("clear local preview"),
        screenshot: {
            name: "screen.jpg",
            mimetype: "image/jpeg",
            blob: new Blob(["screenshot"], { type: "image/jpeg" }),
            previewUrl: "blob:feedback-preview",
            width: 1440,
            height: 900,
        },
        captureState: "ready",
    });
    expect(".o-usl-FeedbackPanel-screenshot img").toHaveCount(1);
    expect(".o-usl-FeedbackPanel-screenshot input").toBeChecked();
    expect("p.o-usl-FeedbackPanel-sharing").toHaveCount(1);
    expect(".o-usl-FeedbackPanel-sharing").toHaveText("Sent to Gemini · visible to internal users.");
    expect(".o-usl-FeedbackPanel-sharing").not.toHaveText(/25 recent report titles/);
    expect(".o-usl-FeedbackPanel-sharing details").toHaveCount(0);
    expect.verifySteps(["start"]);
    await contains("#usl_feedback_message").edit("The page preview shows the issue.");
    await contains(".o-usl-FeedbackPanel button:contains('Send feedback')").click();
    await animationFrame();
    expect.verifySteps(["upload screenshot", "submit", "clear local preview"]);
});

test("deselecting a local page preview releases it without uploading", async () => {
    mockFeedbackStart();
    const component = await mountFeedbackPanel({
        clearScreenshot: () => expect.step("release local preview"),
        screenshot: {
            name: "screen.jpg",
            mimetype: "image/jpeg",
            blob: new Blob(["screenshot"], { type: "image/jpeg" }),
            previewUrl: "blob:feedback-preview",
            width: 1440,
            height: 900,
        },
        captureState: "ready",
    });
    await component.toggleScreenshot();
    await animationFrame();
    expect(".o-usl-FeedbackPanel-screenshot input").not.toBeChecked();
    expect.verifySteps(["release local preview"]);
});

test("capture fallback keeps default page details and manual attachments usable", async () => {
    let attachmentId = 90;
    onRpc("usl.feedback.submission", "feedback_start", () => ({
        draft_id: 42,
        context_available: true,
        include_page_context: true,
        recent: [],
    }));
    onRpc("usl.feedback.submission", "feedback_add_attachment", ({ args }) => {
        expect(args.at(-1)).toBe(false);
        return { id: attachmentId++, name: args[1], mimetype: args[2] };
    });
    await mountWithCleanup(FeedbackPanel, {
        props: {
            close() {},
            pageContext: { action_id: 7, model: "project.task", res_id: 9 },
            screenshot: false,
            captureState: "error",
        },
    });
    await waitFor("#usl_feedback_context");
    expect(".o-usl-FeedbackPanel").toHaveText(/Page preview unavailable/);
    expect("#usl_feedback_context").toBeChecked();
    await contains("#usl_feedback_files").click();
    await setInputFiles(
        new File(["reproduction"], "reproduction.txt", { type: "text/plain" })
    );
    await waitFor(".o-usl-FeedbackPanel .badge:contains('reproduction.txt')");
    expect(".o-usl-FeedbackPanel").toHaveText(/reproduction.txt/);
    expect("#usl_feedback_files").not.toHaveAttribute("disabled");
});

test("first message creates the conversation with page details selected by default", async () => {
    mockFeedbackStart();
    onRpc("usl.feedback.submission", "feedback_submit_initial", ({ args }) => {
        expect(args.slice(1)).toEqual([
            "The next action disappears after reload.",
            true,
        ]);
        expect.step("created inbox task");
        return feedbackTask({ agent_state: "queued" });
    });
    onRpc("project.task", "feedback_poll_agent", () =>
        feedbackTask({ agent_state: "waiting" })
    );
    await mountFeedbackPanel();
    await contains("#usl_feedback_message").edit(
        "The next action disappears after reload."
    );
    await contains(".o-usl-FeedbackPanel button:contains('Send feedback')").click();
    await animationFrame();
    expect(".o-test-FeedbackChatter").toHaveCount(1);
    expect(".o-test-FeedbackChatter").toHaveAttribute("data-composer", "enabled");
    expect(".o-usl-FeedbackPanel-journeyStep.active").toHaveText(/Describe/);
    expect.verifySteps(["created inbox task"]);
});

test("Command or Control Enter sends the first message", async () => {
    mockFeedbackStart();
    onRpc("usl.feedback.submission", "feedback_submit_initial", ({ args }) => {
        expect(args[1]).toBe("The first message should use the chat shortcut.");
        expect.step("shortcut submitted");
        return feedbackTask({ agent_state: "waiting" });
    });
    const component = await mountFeedbackPanel();
    component.state.message = "The first message should use the chat shortcut.";
    let prevented = false;

    component.onInitialKeydown({
        key: "Enter",
        metaKey: true,
        ctrlKey: false,
        isComposing: false,
        preventDefault: () => (prevented = true),
    });
    await animationFrame();

    expect(prevented).toBe(true);
    expect.verifySteps(["shortcut submitted"]);
});

test("My feedback shows a readable status and next step", async () => {
    const task = feedbackTask({
        name: "The full feedback title remains readable without a clipped status badge",
    });
    mockFeedbackStart([task]);
    onRpc("project.task", "feedback_recent", () => [task]);
    await mountFeedbackPanel();

    await contains(".o-usl-FeedbackPanel-nav button:contains('My feedback')").click();

    expect(".o-usl-FeedbackPanel-feedbackItem").toHaveCount(1);
    expect(".o-usl-FeedbackPanel-feedbackItem").toHaveText(
        /Feedback #71 · Inbox.*Needs your reply.*full feedback title.*Reply in the chat/s
    );
    expect(".o-usl-FeedbackPanel button:contains('Open board')").toHaveCount(1);
});

test("My feedback shows the board progress over a stale assistant state", async () => {
    const cards = [
        feedbackTask({ id: 71, name: "Moved to Build", stage: "Build", progress: "in_progress" }),
        feedbackTask({ id: 72, name: "Waiting in review", stage: "Review", progress: "review" }),
        feedbackTask({
            id: 73,
            name: "Shipped",
            stage: "Release",
            progress: "done",
            state: "1_done",
        }),
        feedbackTask({ id: 74, name: "Still a draft", progress: "inbox" }),
    ];
    mockFeedbackStart(cards);
    onRpc("project.task", "feedback_recent", () => cards);
    await mountFeedbackPanel();

    await contains(".o-usl-FeedbackPanel-nav button:contains('My feedback')").click();

    expect(".o-usl-FeedbackPanel-feedbackItem").toHaveCount(4);
    expect(".o-usl-FeedbackPanel-feedbackItem:eq(0)").toHaveText(/Build.*In progress/s);
    expect(".o-usl-FeedbackPanel-feedbackItem:eq(1)").toHaveText(/Review.*In review/s);
    expect(".o-usl-FeedbackPanel-feedbackItem:eq(2)").toHaveText(/Release.*Done/s);
    expect(".o-usl-FeedbackPanel-feedbackItem:eq(0)").not.toHaveText(/Needs your reply/);
    expect(".o-usl-FeedbackPanel-feedbackItem:eq(3)").toHaveText(/Needs your reply/);
});

test("My feedback is not replaced by a late new-conversation draft", async () => {
    const draft = new Deferred();
    const task = feedbackTask({ name: "Saved feedback remains visible" });
    let starts = 0;
    onRpc("usl.feedback.submission", "feedback_start", () => {
        starts++;
        if (starts === 1) {
            return {
                draft_id: 41,
                context_available: true,
                include_page_context: true,
                assistant_mode: "local",
                recent: [task],
            };
        }
        return draft;
    });
    onRpc("project.task", "feedback_recent", () => [task]);
    await mountFeedbackPanel();

    await contains(".o-usl-FeedbackPanel-nav button:contains('New')").click();
    await contains(".o-usl-FeedbackPanel-nav button:contains('My feedback')").click();
    expect(".o-usl-FeedbackPanel-feedbackItem").toHaveCount(1);

    draft.resolve({
        draft_id: 42,
        context_available: true,
        include_page_context: true,
        assistant_mode: "local",
        recent: [task],
    });
    await animationFrame();
    expect(".o-usl-FeedbackPanel-feedbackItem").toHaveCount(1);
});

test("conversation renders processing, clarification, error, ready, and success states", async () => {
    mockFeedbackStart();
    const component = await mountFeedbackPanel();
    Object.assign(component.state, {
        phase: "conversation",
        task: feedbackTask({ agent_state: "processing" }),
    });
    await animationFrame();
    expect(".o-test-AgentActivity").toHaveText(/Reading your report/);
    expect(".o-test-FeedbackChatter").toHaveAttribute("data-composer", "disabled");
    expect(".o-test-FeedbackChatter").toHaveAttribute(
        "data-placeholder",
        "The feedback agent is replying…"
    );

    component.state.task = feedbackTask({ agent_state: "waiting" });
    await animationFrame();
    expect(".o-usl-FeedbackPanel-taskBar").toHaveCount(0);
    expect(".o-usl-FeedbackPanel-currentTab").toHaveText(
        /Feedback #71.*Needs your reply/s
    );
    expect(".o-test-FeedbackChatter").toHaveAttribute("data-composer", "enabled");
    expect(".o-test-FeedbackChatter").toHaveAttribute(
        "data-placeholder",
        "Reply to the feedback agent…"
    );

    component.state.task = feedbackTask({
        agent_state: "error",
        agent_error: "The assistant couldn’t reply. Your feedback is saved.",
    });
    await animationFrame();
    expect(".o-test-AgentError").toHaveText(/feedback is saved/);
    expect(".o-test-AgentError button").toHaveText("Try again");

    component.state.task = feedbackTask({ agent_state: "ready" });
    await animationFrame();
    expect(".o-usl-FeedbackPanel-journeyStep.active").toHaveText(/Review/);
    expect(".o-usl-FeedbackPanel-readyBar").toHaveText(/Draft ready/);
    expect(".o-usl-FeedbackPanel-readyBar").toHaveText(/Clarify the reload status/);
    expect(".o-usl-FeedbackPanel-readyBar").toHaveText(
        /After reload, the next action is unclear/
    );
    expect(".o-usl-FeedbackPanel-readyBar").toHaveText(/Review full draft/);
    expect(".o-usl-FeedbackPanel-readyBar").toHaveText(/Edit draft/);
    expect(".o-usl-FeedbackPanel-readyBar").toHaveText(/Send feedback/);
    expect(".o-usl-FeedbackPanel-readyBar button").toHaveCount(3);
    component.action = {
        async doAction(action) {
            expect(action.res_id).toBe(71);
            expect(action.target).toBe("current");
            expect.step("draft opened");
        },
    };
    await contains(".o-usl-FeedbackPanel-readyBar button:contains('Review full draft')").click();
    expect(".o-usl-FeedbackPanel-conversation").toHaveCount(1);
    expect.verifySteps(["draft opened"]);

    component.state.task = feedbackTask({ agent_state: "triaged", stage: "Triage" });
    await animationFrame();
    expect(".o-usl-FeedbackPanel-journeyStep.active").toHaveText(/Send/);
    expect(".o-usl-FeedbackPanel-sentBar").toHaveText(/With the product team/);
    expect(".o-test-FeedbackChatter").toHaveAttribute("data-composer", "enabled");
    expect(".o-test-FeedbackChatter").toHaveAttribute(
        "data-placeholder",
        "Message the product team…"
    );
});

test("poll completion refreshes the open chat without changing tabs", async () => {
    mockFeedbackStart();
    onRpc("project.task", "feedback_poll_agent", () =>
        feedbackTask({ agent_state: "waiting" })
    );
    const component = await mountFeedbackPanel();
    Object.assign(component.state, {
        phase: "conversation",
        task: feedbackTask({ agent_state: "processing" }),
    });
    component.env.bus.addEventListener("MAIL:RELOAD-THREAD", ({ detail }) => {
        expect(detail).toEqual({ model: "project.task", id: 71 });
        expect.step("thread refreshed");
    });
    await animationFrame();

    await component.poll();
    await animationFrame();

    expect(".o-usl-FeedbackPanel-currentTab").toHaveText(
        /Feedback #71.*Needs your reply/s
    );
    expect(".o-test-FeedbackChatter").toHaveAttribute("data-composer", "enabled");
    expect.verifySteps(["thread refreshed"]);
});

test("posting a clarification returns the open conversation to agent processing", async () => {
    mockFeedbackStart();
    onRpc("project.task", "feedback_queue_chat_reply", ({ args }) => {
        expect(args[0]).toEqual([71]);
        expect.step("chat reply queued");
        return feedbackTask({ agent_state: "queued" });
    });
    onRpc("project.task", "feedback_poll_agent", () =>
        feedbackTask({ agent_state: "queued" })
    );
    const component = await mountFeedbackPanel();
    Object.assign(component.state, {
        phase: "conversation",
        task: feedbackTask({ agent_state: "waiting" }),
    });
    await animationFrame();

    await component.onMessagePosted();
    await animationFrame();

    expect(".o-test-AgentActivity").toHaveText(/Reading your report/);
    expect(".o-test-FeedbackChatter").toHaveAttribute("data-composer", "disabled");
    expect.verifySteps(["chat reply queued"]);
});

test("reporter can withdraw feedback from its tab and the conversation becomes read-only", async () => {
    mockFeedbackStart();
    onRpc("project.task", "feedback_withdraw", ({ args }) => {
        expect(args[0]).toEqual([71]);
        expect.step("withdrawn");
        return feedbackTask({ withdrawn: true, can_withdraw: false });
    });
    const component = await mountFeedbackPanel();
    Object.assign(component.state, {
        phase: "conversation",
        task: feedbackTask(),
    });
    await animationFrame();

    await contains("button[aria-label='Feedback actions']").click();
    await contains(".dropdown-item:contains('Withdraw feedback')").click();
    expect(".modal-title").toHaveText("Withdraw feedback?");
    await contains(".modal-footer .btn-danger:contains('Withdraw')").click();
    await animationFrame();

    expect(".o-usl-FeedbackPanel-currentTab").toHaveText(/Withdrawn/);
    expect(".o-usl-FeedbackPanel-withdrawnBar").toHaveText(/Feedback withdrawn/);
    expect(".o-test-FeedbackChatter").toHaveAttribute("data-composer", "disabled");
    expect.verifySteps(["withdrawn"]);
});

test("reporter confirmation is guarded by the ready card and updates to Triage", async () => {
    mockFeedbackStart();
    onRpc("project.task", "feedback_confirm_triage", ({ args }) => {
        expect(args[0]).toEqual([71]);
        expect.step("confirmed");
        return feedbackTask({ agent_state: "triaged", stage: "Triage" });
    });
    const component = await mountFeedbackPanel();
    Object.assign(component.state, {
        phase: "conversation",
        task: feedbackTask({ agent_state: "ready" }),
    });
    await animationFrame();
    await contains(".o-usl-FeedbackPanel-readyBar button:contains('Send feedback')").click();
    expect(".o-usl-FeedbackPanel-sentBar").toHaveText(/With the product team/);
    expect.verifySteps(["confirmed"]);
});

test("opening the board keeps the floating feedback conversation open", async () => {
    mockFeedbackStart();
    onRpc("project.project", "feedback_open_board", () => ({
        type: "ir.actions.act_window",
        name: "Product Feedback",
        res_model: "project.task",
        views: [[false, "kanban"]],
        domain: [],
        context: {},
        help: "<p class='o_view_nocontent_smiling_face'>No feedback yet</p>",
    }));
    const component = await mountFeedbackPanel({
        close: () => expect.step("closed"),
    });
    component.action = {
        async doAction(action) {
            expect(String(action.help)).toMatch(/<p class='o_view_nocontent_smiling_face'>/);
            expect.step("board opened");
        },
    };

    await component.openBoard();

    expect.verifySteps(["board opened"]);
});

test("opening a feedback task folds the chat window before navigation", async () => {
    mockFeedbackStart();
    const component = await mountFeedbackPanel({
        fold: () => expect.step("folded"),
    });
    component.action = {
        async doAction(action) {
            expect(action.res_id).toBe(71);
            expect.step("task opened");
        },
    };

    await component.openTask(feedbackTask());

    expect.verifySteps(["folded", "task opened"]);
});

test("draft and provider errors preserve recovery actions and reporter input", async () => {
    mockFeedbackStart();
    const component = await mountFeedbackPanel();
    await contains("#usl_feedback_message").edit("Keep this text while recovering.");
    component.showError({ message: "The network request timed out." });
    await animationFrame();
    expect(".o-usl-FeedbackPanel .alert-danger").toHaveText(/timed out/);
    expect("#usl_feedback_message").toHaveValue("Keep this text while recovering.");

    Object.assign(component.state, {
        phase: "start_error",
        error: "Feedback could not load.",
    });
    await animationFrame();
    expect(".o-usl-FeedbackPanel [role='alert']").toHaveText(/could not load/);
    expect(".o-usl-FeedbackPanel [role='alert'] button").toHaveText("Try again");
});


test("local feedback explains its recipient without showing Gemini sharing details", async () => {
    onRpc("usl.feedback.submission", "feedback_start", () => ({
        draft_id: 41, recent: [], assistant_mode: "local",
    }));
    await mountFeedbackPanel();
    expect(".o-usl-FeedbackPanel-sharing").toHaveText("Local replies · visible to internal users.");
    expect(".o-usl-FeedbackPanel-sharing").not.toHaveText(/Gemini/);
    expect(".o-usl-FeedbackPanel-sharing details").toHaveCount(0);
});

test("page details note follows the Page details switch, which stays under the pointer", async () => {
    onRpc("usl.feedback.submission", "feedback_start", () => ({
        draft_id: 42, recent: [], assistant_mode: "local", context_available: true,
        include_page_context: true,
    }));
    await mountFeedbackPanel({
        pageContext: {
            action_id: 7, model: "project.task",
            navigation: [{ action_id: 7, model: "project.task" }],
        },
    });
    const note = "div.small.text-muted:contains('Recent pages included.')";
    // Measured from the message box above it, so a scroll of the panel cannot pass for a move.
    const switchPlace = () => {
        const box = queryOne("#usl_feedback_message").getBoundingClientRect();
        const toggle = queryOne("#usl_feedback_context").getBoundingClientRect();
        return [Math.round(toggle.left - box.left), Math.round(toggle.top - box.top)];
    };
    await waitFor(note);
    expect(".o-usl-FeedbackPanel").not.toHaveText(/Last 5 pages/);
    const place = switchPlace();
    await contains("#usl_feedback_context").click();
    expect(note).toHaveCount(0);
    expect(switchPlace()).toEqual(place);
    await contains("#usl_feedback_context").click();
    expect(note).toHaveCount(1);
    expect(switchPlace()).toEqual(place);
});

test("feedback accepts typing before the draft and page preview are ready", async () => {
    const response = new Deferred();
    onRpc("usl.feedback.submission", "feedback_start", () => response);
    const component = await mountFeedbackPanel({ captureState: "preparing" }, false);
    await contains("#usl_feedback_message").edit("[QA] Keep my report while preparing.");
    expect(".o-usl-FeedbackPanel-submit button").not.toBeEnabled();
    expect(".o-usl-FeedbackPanel-previewStatus").toHaveCount(1);
    expect(".o-usl-FeedbackPanel-sharing").toHaveCount(0);
    response.resolve({ draft_id: 41, recent: [], assistant_mode: "off" });
    await animationFrame();
    expect("#usl_feedback_message").toHaveValue("[QA] Keep my report while preparing.");
    expect(".o-usl-FeedbackPanel-submit button").toBeEnabled();
    expect(component.state.message).toBe("[QA] Keep my report while preparing.");
    expect(".o-usl-FeedbackPanel-sharing").toHaveText("Assistant off · visible to internal users.");
    expect(".o-usl-FeedbackPanel-sharing").not.toHaveText(/25 recent report titles/);
    expect(".o-usl-FeedbackPanel-sharing details").toHaveCount(0);
});

test("pasted images use the existing bounded attachment path and text paste remains native", async () => {
    mockFeedbackStart();
    const component = await mountFeedbackPanel();
    let prevented = false;
    const image = new File(["[QA] image"], "clipboard.png", { type: "image/png" });
    onRpc("usl.feedback.submission", "feedback_add_attachment", ({ args }) => {
        expect(args[1]).toBe("clipboard.png");
        expect(args[2]).toBe("image/png");
        expect(args[4]).toBe(false);
        return { id: 123, name: "clipboard.png" };
    });
    await component.onInitialPaste({
        clipboardData: { items: [{ kind: "file", type: "image/png", getAsFile: () => image }] },
        preventDefault: () => { prevented = true; },
    });
    expect(prevented).toBe(true);
    expect(component.state.attachments).toEqual([{ id: 123, name: "clipboard.png" }]);
    prevented = false;
    await component.onInitialPaste({
        clipboardData: { items: [{ kind: "string", type: "text/plain" }] },
        preventDefault: () => { prevented = true; },
    });
    expect(prevented).toBe(false);
});

test("sharing navigation keeps only five distinct technical steps", () => {
    const service = new FeedbackChatWindowService({}, {});
    for (let id = 1; id <= 8; id++) {
        service.recordNavigation({ action: id, model: "project.task", token: "secret", resId: id });
    }
    service.recordNavigation({ action: 8, model: "project.task" });
    expect(service.navigation).toEqual([4, 5, 6, 7, 8].map((action_id) => ({ action_id, model: "project.task" })));
    expect(JSON.stringify(service.navigation)).not.toMatch(/secret|token|resId/);
});

test("sending before capture completes releases the late preview", () => {
    const service = new FeedbackChatWindowService({ bus: { trigger() {} } }, {
        "mail.store": { chatHub: { opened: [], maxOpened: 1 } },
    });
    const captureId = service.beginCapture({});
    service.clearScreenshot();
    let released = false;
    service.completeCapture(captureId, { release: () => { released = true; } });
    expect(released).toBe(true);
    expect(service.screenshot).toBe(false);
});

test.tags("mobile");
test("the mobile feedback composer sends without refocusing its input", async () => {
    const input = { blur: () => expect.step("blur"), focus: () => expect.step("focus") };
    const composer = {
        ui: { isSmall: true }, ref: { el: input }, state: { active: true },
        canProcessMessage: true,
        props: { composer: { attachments: [], composerHtml: "[QA] Reply", autofocus: 1 },
            onPostCallback: () => expect.step("posted") },
        clear: () => expect.step("clear"),
    };
    await FeedbackComposer.prototype.processMessage.call(composer, async () => expect.step("send"));
    expect.verifySteps(["blur", "send", "posted", "clear"]);
    expect(composer.props.composer.autofocus).toBe(0);
    expect(composer.state.active).toBe(true);
});


test("a pending page preview reserves one of ten attachment slots", async () => {
    mockFeedbackStart();
    const component = await mountFeedbackPanel({ captureState: "preparing" });
    component.state.attachments = Array.from({ length: 9 }, (_, id) => ({ id, name: "[QA] image.png" }));
    let warned = false;
    component.notification = { add: () => { warned = true; } };
    onRpc("usl.feedback.submission", "feedback_add_attachment", () => { throw new Error("No upload expected at capacity"); });
    await component.addFiles([new File(["[QA]"], "clipboard.png", { type: "image/png" })]);
    expect(warned).toBe(true);
    expect(component.state.attachments).toHaveLength(9);
});


test("a second conversation cannot send or attach against the preceding draft", async () => {
    const response = new Deferred();
    let calls = 0;
    onRpc("usl.feedback.submission", "feedback_start", () => {
        calls++;
        return calls === 1 ? { draft_id: 41, recent: [], assistant_mode: "off" } : response;
    });
    const component = await mountFeedbackPanel();
    component.state.phase = "conversation";
    component.state.task = feedbackTask();
    const starting = component.newConversation();
    await animationFrame();
    await contains("#usl_feedback_message").edit("[QA] A separate report");
    expect(component.state.draftId).toBe(false);
    expect(".o-usl-FeedbackPanel-submit button").not.toBeEnabled();
    expect("#usl_feedback_files").not.toBeEnabled();
    onRpc("usl.feedback.submission", "feedback_submit_initial", () => { throw new Error("Do not submit the preceding draft"); });
    await component.submitInitial();
    response.resolve({ draft_id: 42, recent: [], assistant_mode: "off" });
    await starting;
    await animationFrame();
    expect(component.state.draftId).toBe(42);
    expect("#usl_feedback_message").toHaveValue("[QA] A separate report");
    expect(".o-usl-FeedbackPanel-submit button").toBeEnabled();
});


test("completed native action navigation records feedback history and keeps the palette command", async () => {
    patchWithCleanup(FeedbackPanel.components, { FeedbackChatter: TestChatter });
    await mountWithCleanup(WebClient);
    const action = getService("action");
    const feedback = getService("usl_feedback.chat_window");
    await action.doAction({ id: 501, type: "ir.actions.act_window", name: "[QA] First screen",
        res_model: "res.partner", views: [[false, "list"]] });
    await action.doAction({ id: 502, type: "ir.actions.act_window", name: "[QA] Second screen",
        res_model: "res.partner", views: [[false, "list"]] });
    expect(feedback.navigation.slice(-2)).toEqual([
        { action_id: 501, model: "res.partner" }, { action_id: 502, model: "res.partner" },
    ]);
    expect(getService("command").getCommands(document.body).some(({ name }) => name === "Send product feedback")).toBe(true);
    await press(["Control", "k"]);
    await waitFor(".o_command_palette");
    expect("#o_command_0").toHaveText("Send product feedback");
    expect("#o_command_0").toHaveAttribute("aria-selected", "true");
    await press("escape");
    await waitForNone(".o_command_palette");
    getService("dialog").add(ConfirmationDialog, { body: "[QA] Keep this modal open", confirm() {} });
    await waitFor(".o_dialog");
    await press(["Control", "k"]);
    await waitFor(".o_command_palette");
    expect("#o_command_0").toHaveText("Send product feedback");
    let currentContext;
    onRpc("usl.feedback.submission", "feedback_start", ({ args }) => {
        currentContext = args[0];
        return { draft_id: 41, recent: [], assistant_mode: "off" };
    });
    await contains("#o_command_0").click();
    await waitForNone(".o_command_palette");
    await waitFor(".o-usl-FeedbackChatWindow-active");
    await animationFrame();
    expect(".o_dialog").toHaveCount(1);
    expect(".o-usl-FeedbackChatWindow").toHaveClass("o-usl-FeedbackChatWindow-active");
    await waitFor("#usl_feedback_files:enabled");
    expect(currentContext.navigation.at(-1).action_id).toBe(502);
    const originalContext = currentContext;
    getService("dialog").closeAll();
    await waitForNone(".o_dialog");
    onRpc("usl.feedback.submission", "feedback_add_attachment", () => ({ id: 173, name: "[QA] page.jpg" }));
    onRpc("usl.feedback.submission", "feedback_submit_initial", () => feedbackTask());
    onRpc("project.task", "feedback_poll_agent", () => feedbackTask());
    await contains("#usl_feedback_message").edit("[QA] First report");
    await contains(".o-usl-FeedbackPanel-submit button").click();
    await waitFor(".o-test-FeedbackChatter");
    await action.doAction({ id: 503, type: "ir.actions.act_window", name: "[QA] Third screen",
        res_model: "res.partner", views: [[false, "list"]] });
    await contains(".o-usl-FeedbackPanel-header button:contains('New')").click();
    await waitFor("#usl_feedback_files:enabled");
    expect(currentContext.navigation.at(-1).action_id).toBe(503);
    expect(originalContext.navigation.at(-1).action_id).toBe(502);
    await contains(".o-usl-FeedbackPanel-close").click();
});


test("New refreshes page evidence while refocusing a saved conversation does not", async () => {
    let supplied;
    onRpc("usl.feedback.submission", "feedback_start", ({ args }) => {
        supplied = args[0];
        return { draft_id: 41, recent: [], assistant_mode: "off" };
    });
    const refreshed = { action_id: 502, model: "res.partner", navigation: [{ action_id: 502, model: "res.partner" }] };
    let refreshes = 0;
    const component = await mountFeedbackPanel({
        refreshContext: () => { refreshes++; return refreshed; },
    });
    component.state.task = feedbackTask();
    component.state.phase = "conversation";
    component.showConversation();
    expect(refreshes).toBe(0);
    await component.newConversation();
    expect(supplied).toEqual(refreshed);
    expect(refreshes).toBe(1);
});


test.tags("desktop");
test("reopening folded feedback reclaims native dialog focus without losing its draft", async () => {
    mockFeedbackStart();
    patchWithCleanup(FeedbackPanel.components, { FeedbackChatter: TestChatter });
    await mountWithCleanup(WebClient);
    const feedback = getService("usl_feedback.chat_window");
    const ui = getService("ui");
    for (let cycle = 0; cycle < 2; cycle++) {
        feedback.openFeedback();
        await waitFor("#usl_feedback_files:enabled");
        await contains("#usl_feedback_message").edit("[QA] Keep this existing draft");
        await contains(".o-usl-FeedbackPanel-fold").click();
        getService("dialog").add(ConfirmationDialog, { body: "[QA] Later modal", confirm() {} });
        await waitFor(".o_dialog");
        const modal = ui.activeElement;
        await press(["Control", "k"]);
        await waitFor(".o_command_palette");
        await contains("#o_command_0").click();
        await waitForNone(".o_command_palette");
        await animationFrame();
        const root = document.querySelector(".o-usl-FeedbackChatWindow");
        expect(ui.activeElement).toBe(root);
        expect(root).toHaveClass("o-usl-FeedbackChatWindow-active");
        expect("#usl_feedback_message").toHaveValue("[QA] Keep this existing draft");
        await contains(".o-usl-FeedbackPanel-fold").click();
        await waitFor(".o-usl-FeedbackChatWindow.d-none");
        expect(ui.activeElement).toBe(modal);
        await press("Tab");
        expect(document.activeElement.closest(".o_dialog")).not.toBe(null);
        await contains(".o-usl-FeedbackChatBubble-button").click();
        await animationFrame();
        expect(ui.activeElement).toBe(root);
        expect("#usl_feedback_message").toHaveValue("[QA] Keep this existing draft");
        await contains(".o-usl-FeedbackPanel-close").click();
        await waitForNone(".o-usl-FeedbackChatWindow");
        expect(ui.activeElement).toBe(modal);
        expect(".o_dialog").toHaveCount(1);
        await press("Tab");
        expect(document.activeElement.closest(".o_dialog")).not.toBe(null);
        getService("dialog").closeAll();
        await waitForNone(".o_dialog");
    }
});
