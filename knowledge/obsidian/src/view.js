import { FileView, Notice } from "obsidian";

import { mount } from "../../editor/src/index.jsx";
import { t } from "./words.js";

export const LIVE_VIEW = "usl-canvas-live";
const RETRY = 5000;

/** A shared .canvas file, opened through the live service instead of the disk. */
export class LiveCanvasView extends FileView {
    constructor(leaf, plugin) {
        super(leaf);
        this.plugin = plugin;
        this.icon = "users";
        this.navigation = true;
        this.addAction("layout-dashboard", t("Open with Obsidian’s own canvas"), () => this.openNative());
        this.addAction("external-link", t("Open in Odoo"), () => this.openOdoo());
    }

    getViewType() {
        return LIVE_VIEW;
    }

    canAcceptExtension(extension) {
        return extension === "canvas";
    }

    async onLoadFile(file) {
        await super.onLoadFile(file);
        this.start();
    }

    async onUnloadFile(file) {
        this.stop();
        await super.onUnloadFile(file);
    }

    openNative() {
        this.leaf.setViewState({ type: "canvas", state: { file: this.file.path, withoutLive: true }, active: true });
    }

    openOdoo() {
        const canvas = this.plugin.shared(this.file.path);
        canvas && window.open(this.plugin.odoo.page(`odoo/${canvas.id}/canvas`));
    }

    stop() {
        window.clearTimeout(this.retry);
        this.editor?.unmount();
        this.editor = null;
        this.contentEl.empty();
    }

    /** Say why the canvas is not live, and what can be done about it. */
    explain(message, ...buttons) {
        this.stop();
        const box = this.contentEl.createDiv("usl-canvas-message");
        box.createEl("p", { text: message });
        for (const [label, action, main] of [...buttons, [t("Open without live editing"), () => this.openNative()]]) {
            box.createEl("button", { text: label, cls: main ? "mod-cta" : "" }).addEventListener("click", action);
        }
    }

    explainUnlinked() {
        this.explain(t("Link this vault to Odoo to open the canvas with the others."), [t("Link to Odoo"), () => this.plugin.link(), true]);
    }

    async start() {
        this.stop();
        const { file, plugin } = this;
        const canvas = file && plugin.shared(file.path);
        if (!canvas) {
            return this.explain(t("This canvas is no longer shared in Odoo."));
        }
        if (!plugin.odoo.linked) {
            return this.explainUnlinked();
        }
        const { url } = plugin.settings;
        let info;
        try {
            info = await plugin.odoo.canvas(canvas.id, "open_info");
        } catch (error) {
            if (this.file !== file || plugin.settings.url !== url) {
                return;
            }
            if (error.unlinked) {
                return this.explainUnlinked();
            }
            if (error.denied) {
                return this.explain(t("You do not have access to this canvas in Odoo."));
            }
            this.explain(t("Odoo does not answer at %s. Trying again every few seconds.", plugin.settings.url), [t("Try again"), () => this.start(), true]);
            this.retry = window.setTimeout(() => this.start(), RETRY);
            return;
        }
        if (this.file === file && plugin.settings.url === url) {
            plugin.known.uid = info.uid;
            this.editor?.unmount();
            this.contentEl.empty();
            this.editor = mount(this.contentEl.createDiv("usl-canvas-live"), this.host(canvas, info));
        }
    }

    host({ id }, info) {
        const key = this.plugin.keyOf(info.uid, id);
        const call = (method, ...args) => this.plugin.canvas(key, id, method, ...args);
        return {
            key,
            lang: t.lang(),
            user: info.user,
            name: this.file.basename,
            project: info.project,
            isActive: () => this.app.workspace.getActiveViewOfType(LiveCanvasView) === this,
            openSession: async () => {
                try {
                    return await call("open_session");
                } catch (error) {
                    error.unlinked && window.setTimeout(() => this.explainUnlinked());
                    throw error;
                }
            },
            readStages: async () => info.stages,
            // An Odoo from before zones of milestones says nothing about them.
            readMilestones: async () => info.milestones || [],
            readRecords: (refs, complete) => call("read_records", refs, complete),
            previewLink: (url) => call("preview_link", url),
            searchRecords: (query) => call("search_records", query),
            createRecord: ({ title, notes = "", stage = false, milestone = false }) => call("create_record", title, notes, stage, ...(milestone ? [milestone] : [])),
            setField: ({ model, id: record, field, value }) => call("set_field", model, record, field, value),
            choices: this.plugin.choices(),
            searchPeople: (query) => call("search_people", query),
            readComments: () => call("read_comments"),
            addComment: ({ name, card, x, y }) => call("add_comment", name, card, x, y),
            // People talk in Odoo, where the others are told.
            discuss: async ({ url, id: comment }) => window.open(url || this.plugin.odoo.page(`odoo/${id}/canvas?comment=${comment}`)),
            openRecord: ({ url }) => window.open(url),
            openNote: (target, event) => this.openNote(target, event),
            notify: (message) => new Notice(message),
        };
    }

    openNote(target, event) {
        const [path, anchor = ""] = target.split(/(?=#)/, 2);
        const note = this.app.metadataCache.getFirstLinkpathDest(path, this.file.path);
        if (!note) {
            // openLinkText would create an empty note for someone else's private one.
            return new Notice(t("“%s” is not in this vault.", path));
        }
        event.preventDefault();
        this.app.workspace.openLinkText(note.path + anchor, this.file.path, "tab");
    }
}
