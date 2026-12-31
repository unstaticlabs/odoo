import "@mail/chatter/web/chatter_patch";

import { Chatter } from "@mail/chatter/web_portal_project/chatter";
import { Composer } from "@mail/core/common/composer";
import { MessagingMenu } from "@mail/core/public_web/messaging_menu";
import { Thread } from "@mail/core/common/thread";
import { browser } from "@web/core/browser/browser";
import { ConfirmationDialog } from "@web/core/confirmation_dialog/confirmation_dialog";
import { Dropdown } from "@web/core/dropdown/dropdown";
import { DropdownItem } from "@web/core/dropdown/dropdown_item";
import { _t } from "@web/core/l10n/translation";
import { patch } from "@web/core/utils/patch";
import { useAutofocus, useService } from "@web/core/utils/hooks";
import { session } from "@web/session";

import {
    Component,
    markup,
    onMounted,
    onWillUnmount,
    onWillUpdateProps,
    useState,
} from "@odoo/owl";

import { trimEmptyBlocksAround } from "@mail/utils/common/format";


function positiveInteger(value) {
    const normalized = Number(value);
    return Number.isSafeInteger(normalized) && normalized > 0 ? normalized : false;
}

function safeSettingsSection(actionController, root) {
    const props = actionController?.props || {};
    if (props.resModel !== "res.config.settings") {
        return false;
    }
    const selected = root?.querySelector?.(
        ".o_action_manager .o_setting_container .settings_tab .tab.selected[data-key]"
    );
    const candidate = String(selected?.dataset?.key || props.context?.module || "");
    return /^[a-z][a-z0-9_]{0,63}$/.test(candidate) ? candidate : false;
}

export function feedbackPageContext(
    actionController,
    viewport = browser.visualViewport,
    root = document
) {
    const props = actionController?.props || {};
    const action = actionController?.action || {};
    return {
        action_id: positiveInteger(action.id || props.actionId),
        model: typeof props.resModel === "string" ? props.resModel : false,
        res_id: positiveInteger(props.resId),
        settings_section: safeSettingsSection(actionController, root),
        viewport_width: positiveInteger(Math.round(viewport?.width || browser.innerWidth)),
        viewport_height: positiveInteger(Math.round(viewport?.height || browser.innerHeight)),
    };
}

export function pageContextNotice(reason) {
    if (reason === "access_denied") {
        return _t("The page record wasn't included because you can't access it.");
    }
    if (reason === "unavailable") {
        return _t("The page record wasn't available, so it wasn't included.");
    }
    return false;
}

function fileAsBase64(file) {
    return new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onerror = reject;
        reader.onload = () => resolve(String(reader.result).split(",", 2)[1]);
        reader.readAsDataURL(file);
    });
}

// The native chat composer always refocuses after sending. Feedback on a
// phone should return attention to the reply without reopening the keyboard.
export class FeedbackComposer extends Composer {
    async processMessage(callback) {
        if (!this.ui.isSmall) {
            return super.processMessage(callback);
        }
        if (this.props.composer.attachments.some(({ uploading }) => uploading)) {
            this.env.services.notification.add(_t("Please wait while the file is uploading."), { type: "warning" });
        } else if (this.canProcessMessage && this.state.active) {
            this.ref.el?.blur();
            this.state.active = false;
            try {
                await callback(trimEmptyBlocksAround(this.props.composer.composerHtml));
                this.props.onPostCallback?.();
                this.clear();
                this.props.composer.autofocus = 0;
            } finally {
                this.state.active = true;
            }
        }
    }
}

export class FeedbackChatter extends Chatter {
    static template = "usl_feedback.FeedbackChatter";
    static components = { Composer: FeedbackComposer, Thread };
    static props = [
        ...Chatter.props,
        "agentActivity",
        "agentState",
        "busy",
        "onConfirm",
        "onMessagePosted",
        "onOpenTask",
        "onRetry",
        "placeholder",
        "task",
    ];

    async onPostCallback() {
        await super.onPostCallback(...arguments);
        await this.props.onMessagePosted();
    }

    get childSubEnv() {
        return {
            ...super.childSubEnv,
            // This is a task-backed chat, not the form chatter. Use native chat sending.
            inChatter: false,
        };
    }
}

export class FeedbackPanel extends Component {
    static template = "usl_feedback.FeedbackPanel";
    static components = { Dropdown, DropdownItem, FeedbackChatter };
    static props = [
        "captureState?",
        "clearScreenshot?",
        "close",
        "fold?",
        "isSmall?",
        "pageContext",
        "screenshot?",
        "refreshContext?",
    ];

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.notification = useService("notification");
        this.dialog = useService("dialog");
        this.state = useState({
            phase: "loading",
            draftId: false,
            contextAvailable: false,
            includeContext: false,
            message: "",
            screenshotSelected: Boolean(this.props.screenshot),
            previewExpanded: false,
            screenshotAttachmentId: false,
            attachments: [],
            recent: [],
            assistantMode: "local",
            task: false,
            error: false,
            busy: false,
            progressStep: 0,
        });
        this.messageRef = useAutofocus({ refName: "message", mobile: true });
        this.pollTimer = false;
        this.progressTimer = false;
        // A late draft response must not reopen the composer after the user
        // has navigated to their saved feedback.
        this.draftRequestId = 0;
        onMounted(() => this.startDraft());
        onWillUnmount(() => {
            browser.clearTimeout(this.pollTimer);
            browser.clearTimeout(this.progressTimer);
        });
        onWillUpdateProps((nextProps) => {
            if (nextProps.screenshot && nextProps.screenshot !== this.props.screenshot) {
                this.state.screenshotSelected = this.state.attachments.length < 10;
            } else if (!nextProps.screenshot && !this.state.screenshotAttachmentId) {
                this.state.screenshotSelected = false;
            }
        });
    }

    async startDraft(pageContext = this.props.pageContext) {
        const requestId = ++this.draftRequestId;
        this.state.error = false;
        try {
            const result = await this.orm.call(
                "usl.feedback.submission",
                "feedback_start",
                [pageContext]
            );
            if (requestId !== this.draftRequestId) {
                return;
            }
            Object.assign(this.state, {
                phase: "draft",
                draftId: result.draft_id,
                contextAvailable: result.context_available,
                includeContext: result.include_page_context,
                assistantMode: result.assistant_mode,
                recent: result.recent,
            });
        } catch (error) {
            if (requestId !== this.draftRequestId) {
                return;
            }
            this.state.phase = "start_error";
            this.showError(error);
        }
    }

    async retryStartDraft() {
        await this.startDraft();
    }

    async uploadScreenshot() {
        const screenshot = this.props.screenshot;
        if (!screenshot || this.state.screenshotAttachmentId) {
            return;
        }
        const attachment = await this.orm.call(
            "usl.feedback.submission",
            "feedback_add_attachment",
            [
                [this.state.draftId],
                screenshot.name,
                screenshot.mimetype,
                await fileAsBase64(screenshot.blob),
                true,
            ]
        );
        this.state.screenshotAttachmentId = attachment.id;
    }

    async toggleScreenshot() {
        if (this.state.busy) {
            return;
        }
        this.state.busy = true;
        this.state.screenshotSelected = !this.state.screenshotSelected;
        try {
            if (!this.state.screenshotSelected && this.state.screenshotAttachmentId) {
                await this.orm.call(
                    "usl.feedback.submission",
                    "feedback_remove_attachment",
                    [[this.state.draftId], this.state.screenshotAttachmentId]
                );
                this.state.screenshotAttachmentId = false;
            }
            if (!this.state.screenshotSelected) {
                this.props.clearScreenshot?.();
            }
        } catch (error) {
            this.state.screenshotSelected = !this.state.screenshotSelected;
            this.showError(error);
        } finally {
            this.state.busy = false;
        }
    }

    async onFilesSelected(event) {
        await this.addFiles([...event.target.files]);
        event.target.value = "";
    }

    async onInitialPaste(event) {
        const files = [...(event.clipboardData?.items || [])]
            .filter((item) => item.kind === "file" && item.type.startsWith("image/"))
            .map((item) => item.getAsFile()).filter(Boolean);
        if (!files.length || this.state.busy || !this.state.draftId) {
            return;
        }
        event.preventDefault();
        await this.addFiles(files);
    }

    async addFiles(selectedFiles) {
        if (this.state.busy || !this.state.draftId) {
            return;
        }
        const screenshotCount = this.props.captureState === "preparing" || (this.props.screenshot && this.state.screenshotSelected) ? 1 : 0;
        const remaining = Math.max(0, 10 - this.state.attachments.length - screenshotCount);
        const files = selectedFiles.slice(0, remaining);
        if (selectedFiles.length > remaining) {
            this.notification.add(_t("Attach at most 10 files to one feedback item."), { type: "warning" });
        }
        this.state.busy = true;
        try {
            for (const file of files) {
                const attachment = await this.orm.call(
                    "usl.feedback.submission",
                    "feedback_add_attachment",
                    [
                        [this.state.draftId],
                        file.name,
                        file.type || "application/octet-stream",
                        await fileAsBase64(file),
                        false,
                    ]
                );
                this.state.attachments.push(attachment);
            }
        } catch (error) {
            this.showError(error);
        } finally {
            this.state.busy = false;

        }
    }

    async removeAttachment(attachment) {
        try {
            await this.orm.call(
                "usl.feedback.submission",
                "feedback_remove_attachment",
                [[this.state.draftId], attachment.id]
            );
            this.state.attachments = this.state.attachments.filter(
                (item) => item.id !== attachment.id
            );
        } catch (error) {
            this.showError(error);
        }
    }

    async submitInitial() {
        if (!this.state.message.trim() || this.state.busy || !this.state.draftId) {
            return;
        }
        if (this.props.isSmall) {
            this.messageRef.el?.blur();
        }
        this.state.busy = true;
        this.state.error = false;
        try {
            if (this.props.screenshot && this.state.screenshotSelected) {
                await this.uploadScreenshot();
            }
            const task = await this.orm.call(
                "usl.feedback.submission",
                "feedback_submit_initial",
                [[this.state.draftId], this.state.message, this.state.includeContext]
            );
            this.state.task = task;
            this.state.phase = "conversation";
            this.state.screenshotSelected = false;
            this.state.screenshotAttachmentId = false;
            this.props.clearScreenshot?.();
            this.startAgentProgress();
            this.schedulePoll(0);
            const contextNotice = pageContextNotice(task.context_omission_reason);
            if (contextNotice) {
                this.notification.add(contextNotice, { type: "warning" });
            }
        } catch (error) {
            this.showError(error);
        } finally {
            this.state.busy = false;
        }
    }

    onInitialKeydown(event) {
        if (
            event.key !== "Enter" ||
            event.isComposing ||
            !(event.metaKey || event.ctrlKey)
        ) {
            return;
        }
        event.preventDefault();
        this.submitInitial();
    }

    async resumeTask(task) {
        this.state.task = task;
        this.state.phase = "conversation";
        this.startAgentProgress();
        this.schedulePoll(0);
    }

    showConversation() {
        if (!this.state.task) {
            return;
        }
        this.state.phase = "conversation";
        this.startAgentProgress();
        if (["queued", "processing"].includes(this.state.task.agent_state)) {
            this.schedulePoll(0);
        }
    }

    async showRecent() {
        // Invalidate an in-flight startDraft() before fetching the saved list.
        // Otherwise its delayed response can replace the recent phase.
        this.draftRequestId++;
        browser.clearTimeout(this.pollTimer);
        this.stopAgentProgress();
        this.state.error = false;
        this.state.busy = true;
        try {
            this.state.recent = await this.orm.call("project.task", "feedback_recent", []);
            this.state.phase = "recent";
        } catch (error) {
            this.showError(error);
        } finally {
            this.state.busy = false;
        }
    }

    async newConversation() {
        if (this.state.phase === "draft" || (this.state.phase === "loading" && !this.state.task)) {
            return;
        }
        browser.clearTimeout(this.pollTimer);
        this.stopAgentProgress();
        this.state.draftId = false;
        this.state.contextAvailable = false;
        this.state.includeContext = false;
        this.state.phase = "loading";
        this.state.task = false;
        this.state.message = "";
        this.state.error = false;
        this.state.attachments = [];
        this.state.screenshotAttachmentId = false;
        this.state.screenshotSelected = Boolean(this.props.screenshot);
        this.state.previewExpanded = false;
        const pageContext = this.props.refreshContext?.() || this.props.pageContext;
        await this.startDraft(pageContext);
    }

    schedulePoll(delay = 2000) {
        browser.clearTimeout(this.pollTimer);
        this.pollTimer = browser.setTimeout(() => this.poll(), delay);
    }

    async poll() {
        if (!this.state.task) {
            return;
        }
        try {
            const task = await this.orm.call(
                "project.task",
                "feedback_poll_agent",
                [[this.state.task.id]]
            );
            this.state.task = task;
            if (!["queued", "processing"].includes(task.agent_state)) {
                this.refreshConversation(task);
            }
        } catch (error) {
            this.showError(error, false);
        }
        if (["queued", "processing"].includes(this.state.task?.agent_state)) {
            this.schedulePoll();
        } else {
            this.stopAgentProgress();
        }
    }

    refreshConversation(task = this.state.task) {
        if (task) {
            this.env.bus.trigger("MAIL:RELOAD-THREAD", {
                model: "project.task",
                id: task.id,
            });
        }
    }

    async onMessagePosted() {
        if (!this.state.task || this.state.task.withdrawn) {
            return;
        }
        try {
            this.state.task = await this.orm.call(
                "project.task",
                "feedback_queue_chat_reply",
                [[this.state.task.id]]
            );
            if (["queued", "processing"].includes(this.state.task.agent_state)) {
                this.startAgentProgress();
                this.schedulePoll(0);
            }
        } catch (error) {
            this.showError(error, false);
        }
    }

    startAgentProgress() {
        this.stopAgentProgress();
        if (!["queued", "processing"].includes(this.state.task?.agent_state)) {
            return;
        }
        this.state.progressStep = 0;
        const advance = () => {
            if (!["queued", "processing"].includes(this.state.task?.agent_state)) {
                this.stopAgentProgress();
                return;
            }
            this.state.progressStep = Math.min(this.state.progressStep + 1, 3);
            this.progressTimer = browser.setTimeout(advance, 3500);
        };
        this.progressTimer = browser.setTimeout(advance, 2500);
    }

    stopAgentProgress() {
        browser.clearTimeout(this.progressTimer);
        this.progressTimer = false;
    }

    get agentActivity() {
        if (this.state.progressStep === 0) {
            return _t("Reading your report…");
        }
        if (this.state.progressStep === 1) {
            return this.state.task?.screenshot_attachment_id
                ? _t("Looking at the page preview…")
                : _t("Checking the details…");
        }
        if (this.state.progressStep === 2) {
            return _t("Preparing a draft…");
        }
        return _t("Still working…");
    }

    feedbackStatus(task) {
        if (task.withdrawn) {
            return [_t("Withdrawn"), _t("No further action"), "text-bg-secondary"];
        }
        // Once the product team has moved the card out of Inbox, its board progress
        // is the truth; the assistant state only describes the draft conversation.
        const progress = {
            received: [_t("With product team"), _t("Waiting to be planned"), "text-bg-primary"],
            planning: [_t("Being shaped"), _t("The team is scoping it"), "text-bg-primary"],
            in_progress: [_t("In progress"), _t("The team is building it"), "text-bg-info"],
            review: [_t("In review"), _t("Being checked before release"), "text-bg-warning"],
            released: [_t("Released"), _t("Rolling out"), "text-bg-success"],
            done: [_t("Done"), _t("Completed"), "text-bg-success"],
            declined: [_t("Not planned"), _t("Kept for reference"), "text-bg-secondary"],
        };
        if (progress[task.progress]) {
            return progress[task.progress];
        }
        const statuses = {
            queued: [_t("Agent working"), _t("Preparing a draft"), "text-bg-info"],
            processing: [_t("Agent working"), _t("Preparing a draft"), "text-bg-info"],
            waiting: [_t("Needs your reply"), _t("Reply in the chat"), "text-bg-warning"],
            error: [_t("Needs attention"), _t("Open to retry"), "text-bg-danger"],
            ready: [_t("Draft ready"), _t("Review and send"), "text-bg-success"],
            triaged: [_t("With product team"), task.stage, "text-bg-primary"],
        };
        return statuses[task.agent_state] || [task.stage, _t("Open feedback"), "text-bg-secondary"];
    }

    get workflowStep() {
        if (!this.state.task) {
            return 1;
        }
        if (this.state.task.agent_state === "ready") {
            return 2;
        }
        if (this.state.task.agent_state === "triaged" || this.state.task.withdrawn) {
            return 3;
        }
        return 1;
    }

    workflowStepClass(step) {
        return {
            active: this.workflowStep === step,
            complete: this.workflowStep > step,
        };
    }

    feedbackChatLabel(task) {
        const status = this.feedbackStatus(task)[0];
        return _t("Feedback #%(id)s, %(stage)s, %(status)s", {
            id: task.id,
            stage: task.stage,
            status,
        });
    }

    get canPostMessage() {
        return (
            !this.state.busy &&
            !this.state.task?.withdrawn &&
            !["queued", "processing"].includes(this.state.task?.agent_state)
        );
    }

    get composerPlaceholder() {
        if (this.state.task?.withdrawn) {
            return _t("This feedback is withdrawn.");
        }
        if (["queued", "processing"].includes(this.state.task?.agent_state)) {
            return _t("The feedback agent is replying…");
        }
        if (this.state.task?.agent_state === "triaged") {
            return _t("Message the product team…");
        }
        return _t("Reply to the feedback agent…");
    }

    async retry() {
        this.state.busy = true;
        try {
            this.state.task = await this.orm.call(
                "project.task",
                "feedback_retry_agent",
                [[this.state.task.id]]
            );
            this.startAgentProgress();
            this.schedulePoll(0);
        } catch (error) {
            this.showError(error);
        } finally {
            this.state.busy = false;
        }
    }

    async confirmTriage() {
        this.state.busy = true;
        try {
            this.state.task = await this.orm.call(
                "project.task",
                "feedback_confirm_triage",
                [[this.state.task.id]]
            );
            this.refreshConversation();
            this.stopAgentProgress();
        } catch (error) {
            this.showError(error);
        } finally {
            this.state.busy = false;
        }
    }

    confirmWithdraw() {
        this.dialog.add(ConfirmationDialog, {
            title: _t("Withdraw feedback?"),
            body: _t("This stops the feedback process. The conversation and files will stay available."),
            confirmLabel: _t("Withdraw"),
            confirmClass: "btn-danger",
            confirm: () => this.withdrawFeedback(),
        });
    }

    async withdrawFeedback() {
        if (!this.state.task?.can_withdraw || this.state.busy) {
            return false;
        }
        this.state.busy = true;
        try {
            this.state.task = await this.orm.call(
                "project.task",
                "feedback_withdraw",
                [[this.state.task.id]]
            );
            this.refreshConversation();
            this.stopAgentProgress();
            browser.clearTimeout(this.pollTimer);
            return true;
        } catch (error) {
            this.showError(error);
            return false;
        } finally {
            this.state.busy = false;
        }
    }

    async openTask(task = this.state.task) {
        if (!task) {
            return;
        }
        this.props.fold?.();
        await this.action.doAction({
            type: "ir.actions.act_window",
            name: task.name,
            res_model: "project.task",
            res_id: task.id,
            views: [[false, "form"]],
            target: "current",
        });
    }

    async openBoard() {
        const action = await this.orm.call("project.project", "feedback_open_board", []);
        action.name = _t("Feedback");
        action.display_name = action.name;
        if (action.help) {
            action.help = markup(action.help);
        }
        await this.action.doAction(action);
    }

    showError(error, persistent = true) {
        const message =
            error?.data?.message ||
            error?.message ||
            _t("We couldn’t complete that action. Try again.");
        if (persistent) {
            this.state.error = message;
        } else {
            this.notification.add(message, { type: "warning" });
        }
    }
}

patch(MessagingMenu.prototype, {
    setup() {
        super.setup(...arguments);
        this.feedbackChatWindow = useService("usl_feedback.chat_window");
        this.canSendFeedback = session.usl_can_send_feedback !== false;
    },

    onClickFeedback() {
        if (!this.feedbackChatWindow.isClosed) {
            this.feedbackChatWindow.open();
            this.dropdown.close();
            return;
        }
        this.feedbackChatWindow.openFeedback();
        this.dropdown.close();
    },
});
