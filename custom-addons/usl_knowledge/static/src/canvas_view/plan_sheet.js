/* global USLCanvasEditor */
import { onWillUnmount } from "@odoo/owl";
import { browser } from "@web/core/browser/browser";
import { _t } from "@web/core/l10n/translation";

import { FileSheet } from "../file/file_sheet";
import { callFile, callModel, callOdoo, keyOf, opened, person, tellRefused } from "../file/live_files";

export const MAP = "usl.knowledge.map";

/**
 * The plan of a project: its canvases, open side by side, its tasks, and what people
 * put between them. Each canvas stays its own file, asked for with its own number.
 */
export class PlanSheet extends FileSheet {
    static props = {
        projectId: Number,
        // What `open_plan` said.
        plan: Object,
        // The comment that a notification leads to.
        comment: { type: Number, optional: true },
        openFile: Function,
        // The tasks as the search bar asks for them: { load, groupBy }.
        tasks: Object,
        up: Function,
        // Receives `refresh`, for another search.
        handle: Object,
    };

    async start() {
        const { plan, handle } = this.props;
        this.info = { ...plan, name: plan.project };
        const ids = [plan.canvas, ...plan.boards.map(({ id }) => id)].filter(Boolean);
        this.first = { ids: new Set(ids), answer: ids.length ? callOdoo(this.env, "open_sessions", [ids]) : null };
        this.first.answer?.catch(() => {});
        this.state.canvas = plan.project;
        this.editor = USLCanvasEditor.mountPlan(this.root.el, this.canvasHost());
        this.left = opened(this.key, this.editor);
        handle.refresh = () => this.editor.refresh();
    }

    setup() {
        super.setup();
        onWillUnmount(() => (this.props.handle.refresh = null));
    }

    get key() {
        return keyOf(this.props.plan.canvas || `plan-${this.props.projectId}`);
    }

    /** Someone who only reads may have no plan yet: any canvas of the project answers the same. */
    call(method, ...args) {
        const { canvas, boards } = this.props.plan;
        return callFile(this.env, canvas || boards[0]?.id, method, args);
    }

    /** One request for all the canvases that ask at about the same moment, and one before they do. */
    async openSession(id) {
        let { first } = this;
        if (!first.ids.delete(id)) {
            this.asking ??= { ids: [], answer: new Promise((go) => browser.setTimeout(go, 10)).then(() => {
                const { ids } = this.asking;
                this.asking = null;
                return callOdoo(this.env, "open_sessions", [ids]);
            }) };
            this.asking.ids.push(id);
            first = this.asking;
        }
        const { denied, url, http, token } = (await first.answer).find((one) => one.id === id);
        if (denied) {
            throw Object.assign(new Error(_t("You no longer have access to this canvas.")), { denied, refused: true });
        }
        return { url, http, token };
    }

    fileHost(id) {
        return {
            key: keyOf(id),
            user: this.info.user,
            openSession: () => this.openSession(id),
            onEnd: (live) => live.getState().saved || tellRefused(this.notification, live),
        };
    }

    async openRecord(record) {
        await super.openRecord(record);
        this.editor.refresh();
    }

    canvasHost() {
        const { projectId, plan, tasks, up, openFile } = this.props;
        const place = `usl_plan/${person()}/${projectId}`;
        const ask = (method, ...args) => callModel(this.env, MAP, method, [projectId, ...args]);
        const base = super.canvasHost();
        return {
            ...base,
            ...this.fileHost(plan.canvas),
            key: this.key,
            plan: plan.canvas || null,
            canWrite: plan.write,
            boards: plan.boards,
            readBoards: async () => (await ask("open_plan")).boards,
            boardHost: (id) => this.fileHost(id),
            openBoard: (id) => openFile({ id, kind: "canvas" }),
            renameBoard: (id, name) => callFile(this.env, id, "write", [{ name }]),
            createBoard: plan.write && plan.canvas ? async () => (await ask("new_canvas")).id : null,
            readCards: (refs, shown) => ask("read_cards", refs, shown),
            readComments: (ids) => {
                this.discussion.state.shown?.props.thread.fetchNewMessages();
                return callOdoo(this.env, "read_comments", [ids]);
            },
            addComment: ({ canvas, name, card, x, y }) => callFile(this.env, canvas, "add_comment", [name, card, x, y]),
            moveComments: (from, to, cards) => callFile(this.env, from, "move_comments", [to, cards]),
            setField: ({ canvas, model, id, field, value }) => callFile(this.env, canvas, "set_field", [model, id, field, value]),
            tasks: {
                title: _t("Tasks"),
                text: `[${plan.project.replace(/[[\]]/g, "")}](${browser.location.origin}/odoo/project/${projectId}/tasks)`,
                choices: base.choices,
                ...tasks,
            },
            up,
            place: {
                get: () => JSON.parse(browser.sessionStorage.getItem(place) || "null"),
                set: (view) => browser.sessionStorage.setItem(place, JSON.stringify(view)),
            },
        };
    }
}
