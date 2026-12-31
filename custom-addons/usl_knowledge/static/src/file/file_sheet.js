/* global USLCanvasEditor */
import { Component, onMounted, onWillUnmount, onWillUpdateProps, status, useRef, useState } from "@odoo/owl";
import { ConfirmationDialog } from "@web/core/confirmation_dialog/confirmation_dialog";
import { _t } from "@web/core/l10n/translation";
import { rpcBus } from "@web/core/network/rpc";
import { user } from "@web/core/user";
import { useBus, useService } from "@web/core/utils/hooks";
import { useExternalListener } from "@web/owl2/utils";

import { RecordDialog } from "../record_dialog/record_dialog";
import { Discussion, useDiscussion } from "./discussion";
import { callFile, callOdoo, choicesOf, FILES, keyOf, loadEditor, opened, tellRefused } from "./live_files";

/** The address of the page of a file, or of a part of it: "#Heading". */
export const pageOf = ({ id, kind }, heading) => `/odoo/${id}/${kind}${heading ? `?heading=${encodeURIComponent(heading)}` : ""}`;

/** A note or a canvas, written live with the others. It gives the shared editors their access to Odoo. */
export class FileSheet extends Component {
    static template = "usl_knowledge.FileSheet";
    static components = { Discussion };
    static props = {
        id: Number,
        // What `open_info` said, when the page asked already.
        info: { type: Object, optional: true },
        // Go to this part of a note: "#Heading".
        heading: { type: String, optional: true },
        // The comment that a notification leads to.
        comment: { type: Number, optional: true },
        isNew: { type: Boolean, optional: true },
        openFile: Function,
        // Next to a list of files: what a page of its own does not need.
        name: { type: String, optional: true },
        openPage: { type: Function, optional: true },
        close: { type: Function, optional: true },
        // Whether it shows, or is about to.
        isNear: { type: Boolean, optional: true },
        // Whether it takes what is typed nowhere in particular.
        isActive: { type: Function, optional: true },
        // Another name or folder, or gone.
        onChange: { type: Function, optional: true },
        onGone: { type: Function, optional: true },
    };

    setup() {
        // Not through useService(): changes are still sent after the page is left.
        this.orm = this.env.services.orm;
        this.dialog = useService("dialog");
        this.notification = useService("notification");
        this.root = useRef("root");
        this.discussion = useDiscussion();
        this.state = useState({ canvas: "", problem: null });
        onMounted(() => this.start());
        onWillUnmount(() => this.stop());
        // A file that could not start does when Odoo answers, or when the person comes back to it.
        const again = () => this.failed && this.start();
        // Not after the answer to `start` itself: files without their editor would start each other without end.
        useBus(rpcBus, "RPC:RESPONSE", ({ detail: { error, data } }) => error || data.params.method === "open_info" || again());
        useExternalListener(window, "focus", again);
        onWillUpdateProps(({ isNear }) => isNear && !this.props.isNear && again());
    }

    async start() {
        const { id } = this.props;
        this.failed = false;
        try {
            [this.info] = await Promise.all([this.props.info || this.call("open_info"), loadEditor()]);
        } catch (error) {
            if (status(this) !== "destroyed") {
                this.failed = !error.denied;
                this.state.problem = error;
                error.denied && this.props.onGone?.(_t("This file was deleted, or you no longer have access to it."));
            }
            return;
        }
        if (status(this) === "destroyed") {
            return;
        }
        this.state.problem = null;
        const isNote = this.info.kind === "note";
        this.state.canvas = isNote ? "" : this.info.name;
        this.editor = isNote ? USLCanvasEditor.mountNote(this.root.el, this.makeNoteHost()) : USLCanvasEditor.mount(this.root.el, this.canvasHost());
        this.left = opened(keyOf(id), this.editor);
        this.props.heading && this.editor.goTo(this.props.heading);
    }

    get problem() {
        const { expired, refused, message } = this.state.problem;
        if (expired) {
            return _t("Your Odoo session has expired. Sign in, then come back here.");
        }
        return refused ? message : _t("Odoo does not answer. This file opens as soon as it does.");
    }

    // In a new tab: this one holds the changes not sent yet.
    signIn() {
        window.open(`/web/login?${new URLSearchParams({ redirect: window.location.pathname })}`, "_blank");
    }

    stop() {
        if (!this.editor) {
            return;
        }
        const { live } = this.editor;
        const { saved, link } = live.getState();
        this.left();
        this.editor.unmount();
        if (!saved && !live.refused && link !== "live") {
            this.notification.add(_t("Your changes to “%s” are kept on this device. They are sent as soon as Odoo answers.", this.info.name), { type: "info" });
        }
    }

    call(method, ...args) {
        return callFile(this.env, this.props.id, method, args);
    }

    /** What both editors ask. */
    host() {
        return {
            key: keyOf(this.props.id),
            lang: user.lang,
            user: this.info.user,
            name: this.info.name,
            project: this.info.project,
            openSession: async () => {
                const { name, place, ...session } = await this.call("open_session");
                this.named({ name, place });
                return session;
            },
            readRecords: (refs, complete) => this.call("read_records", refs, complete),
            searchRecords: (query) => this.call("search_records", query),
            createRecord: ({ title, notes = "", stage = false, milestone = false }) => this.call("create_record", title, notes, stage, milestone),
            openRecord: (record) => this.openRecord(record),
            choices: choicesOf(this.env),
            searchPeople: (query) => this.call("search_people", query),
            onEnd: (live) => live.getState().saved || tellRefused(this.notification, live),
            signIn: () => this.signIn(),
            notify: (message, type = "danger") => this.notification.add(message, { type }),
        };
    }

    canvasHost() {
        return {
            ...this.host(),
            isActive: () => this.props.isActive?.() ?? true,
            readStages: async () => this.info.stages,
            readMilestones: async () => this.info.milestones,
            previewLink: (url) => this.call("preview_link", url),
            comment: this.props.comment || null,
            readComments: () => {
                // Asked again when one changed: the open discussion may have a new message.
                this.discussion.state.shown?.props.thread.fetchNewMessages();
                return this.call("read_comments");
            },
            addComment: ({ name, card, x, y }) => this.call("add_comment", name, card, x, y),
            discuss: this.discussion.show,
            setField: ({ model, id, field, value }) => this.call("set_field", model, id, field, value),
            openNote: (target, event) => {
                event.preventDefault();
                return this.openLink(target, { newTab: event.metaKey || event.ctrlKey });
            },
        };
    }

    openRecord({ model, id, name }) {
        return new Promise((onClose) => this.dialog.add(RecordDialog, { resModel: model, resId: id, title: name }, { onClose }));
    }

    /** The name and the folder it has now, given here or by somebody else. */
    named(given) {
        const { info, noteHost } = this;
        if (given.name !== info.name || given.place !== info.place) {
            Object.assign(info, given);
            noteHost && Object.assign(noteHost, given);
            status(this) === "destroyed" || this.props.onChange?.(given);
        }
    }

    makeNoteHost() {
        const { info, props } = this;
        const rename = async (name, place) => this.named(await this.call("rename", name, place));
        this.noteHost = {
            ...this.host(),
            place: info.place,
            text: info.text,
            canWrite: info.write,
            isNew: Boolean(props.isNew),
            rename: (name) => rename(name),
            move: (place) => rename(null, place),
            places: () => this.call("read_places"),
            readMentions: () => this.call("read_mentions"),
            openFile: (file, how) => props.openFile(file, how),
            resolve: (names) => this.call("resolve", names),
            sites: info.sites,
            readLinks: (urls) => this.call("read_links", urls),
            links: {
                openLink: (target, how) => this.openLink(target, how),
                suggest: (query) => this.call("suggest", query),
            },
            actions: [
                ...(props.openPage ? [{ name: _t("Open as a page"), run: () => props.openPage({ id: props.id, kind: "note" }) }] : []),
                ...(info.delete ? [{ name: _t("Delete"), run: () => this.delete() }] : []),
            ],
            close: props.close,
        };
        return this.noteHost;
    }

    async openLink(target, { newTab } = {}) {
        const at = target.indexOf("#");
        const [name, heading] = at < 0 ? [target, ""] : [target.slice(0, at), target.slice(at)];
        const [file] = await this.call("resolve", [name]);
        if (file) {
            this.props.openFile(file, { newTab, heading });
        } else if (this.info.write) {
            this.dialog.add(ConfirmationDialog, {
                title: _t("Create this note?"),
                body: _t("“%s” is in none of the notes and canvases you can open.", name),
                confirmLabel: _t("Create the note"),
                confirm: async () => this.props.openFile(await this.call("new_note", name), { isNew: true }),
                cancel: () => {},
            });
        } else {
            this.notification.add(_t("“%s” is in none of the notes and canvases you can open.", name), { type: "info" });
        }
    }

    delete() {
        this.dialog.add(ConfirmationDialog, {
            title: _t("Delete “%s”?", this.info.name),
            body: _t("It leaves the project for everyone. The Git repository keeps its earlier versions."),
            confirmLabel: _t("Delete the note"),
            confirmClass: "btn-danger",
            confirm: async () => {
                await this.orm.call(FILES, "unlink", [[this.props.id]]);
                this.props.onGone?.();
            },
            cancel: () => {},
        });
    }
}
