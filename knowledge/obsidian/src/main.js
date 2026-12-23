import { FuzzySuggestModal, Notice, Platform, Plugin, PluginSettingTab, Setting, TFile, WorkspaceLeaf } from "obsidian";

import { choices, flush, waiting } from "../../editor/src/index.jsx";
import { Odoo } from "./odoo.js";
import { LIVE_VIEW, LiveCanvasView } from "./view.js";
import { t } from "./words.js";
import "./obsidian.css";

const KNOWN = "usl-canvas-known";

class CanvasPicker extends FuzzySuggestModal {
    constructor(plugin) {
        super(plugin.app);
        this.plugin = plugin;
        this.setPlaceholder(t("Search a canvas"));
    }

    getItems() {
        return this.plugin.known.canvases;
    }

    getItemText({ project, name }) {
        return `${project} / ${name}`;
    }

    renderSuggestion(match, element) {
        super.renderSuggestion(match, element);
        if (!this.app.vault.getFileByPath(this.plugin.fileOf(match.item))) {
            element.createEl("small", { text: ` ${t("not in this vault, opens in Odoo")}`, cls: "usl-canvas-elsewhere" });
        }
    }

    onChooseItem(canvas) {
        const file = this.app.vault.getFileByPath(this.plugin.fileOf(canvas));
        file ? this.app.workspace.getLeaf("tab").openFile(file) : window.open(this.plugin.odoo.page(`odoo/${canvas.id}/canvas`));
    }
}

class Settings extends PluginSettingTab {
    constructor(plugin) {
        super(plugin.app, plugin);
        this.plugin = plugin;
    }

    display() {
        const { plugin, containerEl } = this;
        containerEl.empty();
        new Setting(containerEl)
            .setName(t("Odoo address"))
            .setDesc(t("Changing it removes the current link."))
            .addText((field) => field.setValue(plugin.settings.url).inputEl.addEventListener("change", () => plugin.setUrl(field.getValue())));
        const { linked } = plugin.odoo;
        const account = new Setting(containerEl)
            .setName(t("Account"))
            .setDesc(linked ? t("Linked as %s. The key stays on this device; you can revoke it in Odoo, in your preferences.", plugin.known.user || "?") : t("Not linked yet."))
            .addButton((button) => button.setButtonText(linked ? t("Link again") : t("Link to Odoo")).setCta().onClick(() => plugin.link()));
        linked && account.addButton((button) => button.setButtonText(t("Unlink")).onClick(() => plugin.unlink()));
    }
}

export default class UslCanvas extends Plugin {
    async onload() {
        this.settings = { url: "http://localhost:8191", ...(await this.loadData()) };
        this.odoo = new Odoo(this.app, this.settings);
        // Kept on this device, not in the vault: which files open live.
        this.known = this.app.loadLocalStorage(KNOWN) || { user: null, canvases: [] };
        await this.findFolders();
        this.nativeButtons = new WeakMap();

        this.registerView(LIVE_VIEW, (leaf) => new LiveCanvasView(leaf, this));
        this.openSharedFilesLive();
        this.registerObsidianProtocolHandler("usl-canvas", ({ code }) => this.finishLink(code));
        this.addSettingTab((this.tab = new Settings(this)));
        this.addRibbonIcon("users", t("Shared canvases"), () => this.pick());
        this.addCommand({ id: "open", name: t("Open a shared canvas"), callback: () => this.pick() });
        this.registerEvent(this.app.workspace.on("layout-change", () => this.offerLive()));
        this.app.workspace.onLayoutReady(() => {
            this.refresh().then(() => this.sendUnsent());
            this.registerEvent(this.app.vault.on("create", (file) => file instanceof TFile && file.extension === "canvas" && this.refresh()));
        });
    }

    /** Names this person's canvases among what the editor keeps on this device. */
    keyOf(uid, id) {
        return `${this.settings.url}/${uid}/${id}`;
    }

    /**
     * Speaks for the person and the Odoo that `key` names. What still waits for
     * one Odoo never goes to another one: it waits until the vault is linked back.
     */
    async canvas(key, id, method, ...args) {
        if (this.keyOf(this.known.uid, id) !== key) {
            throw new Error(t("This vault is now linked to another Odoo or another person."));
        }
        return this.odoo.canvas(id, method, ...args);
    }

    /** What this person chose on the cards of tasks, for all canvases of this vault. */
    choices() {
        // Those chosen now: the address or the person may change while something waits.
        const [mine, key] = ["", 0].map((id) => this.keyOf(this.known.uid, id));
        return choices({
            key: mine.slice(0, -1),
            lang: t.lang(),
            changeTasks: (chosen) => this.canvas(key, 0, "change_tasks", chosen),
            notify: (message, stays) => new Notice(message, stays ? 0 : undefined),
        });
    }

    /**
     * Sends what was written offline and never sent, without opening the canvas.
     * What waits for another Odoo or another person is named, not forgotten.
     */
    async sendUnsent() {
        const mine = this.odoo.linked ? this.keyOf(this.known.uid, "") : null;
        const all = await waiting();
        const others = all.filter((key) => !mine || !key.startsWith(mine)).map((key) => key.split("/").slice(0, -2).join("/"));
        for (const url of new Set(others)) {
            new Notice(t("Changes that %s has not received wait on this device. Link this vault to it again, as the same person, to send them.", url), 0);
        }
        for (const key of all.filter((key) => mine && key.startsWith(mine))) {
            const id = Number(key.slice(mine.length));
            if (!id) {
                this.choices().send();
                continue;
            }
            flush({
                key,
                user: { name: this.known.user },
                openSession: () => this.canvas(key, id, "open_session"),
                onEnd: (live) => live.getState().saved || this.keepAsFile(live),
            });
        }
    }

    /** Odoo no longer takes these changes: they become a folder of this vault. */
    async keepAsFile(live) {
        const { vault } = this.app;
        const name = t("Changes not sent");
        const folder = `${name} ${new Date().toISOString().replace(/:/g, ".")}`;
        await vault.createFolder(folder);
        for (const [path, file] of live.waitingFiles(name, `${folder}/`)) {
            await (typeof file === "string" ? vault.create(path, file) : vault.createBinary(path, await file.arrayBuffer()));
        }
        // Not before: until here this device still has everything.
        await live.forgetWaiting();
        new Notice(t("You can no longer change a shared canvas. What you wrote is in “%s”.", folder), 0);
    }

    /** A submodule may bring a folder of Knowledge deeper in this vault. */
    async findFolders() {
        const modules = await this.app.vault.adapter.read(".gitmodules").catch(() => "");
        // Git puts a path that holds ";" or "#" between quotes.
        const paths = [...modules.matchAll(/^\s*path\s*=\s*(.+?)\s*$/gm)].map(([, path]) => path.replace(/^"(.*)"$/, "$1").replace(/\\(.)/g, "$1"));
        this.folders = new Map();
        for (const path of paths) {
            const name = path.split("/").pop();
            this.folders.set(name, [...(this.folders.get(name) ?? []), path]);
        }
    }

    fileOf({ path }) {
        const [folder, ...rest] = path.split("/");
        const files = [...(this.folders.get(folder) ?? []), folder].map((place) => [place, ...rest].join("/"));
        // Several folders may have this name: the one that has this canvas.
        return files.find((file) => this.app.vault.getAbstractFileByPath(file)) ?? files[0];
    }

    shared(path) {
        return this.known.canvases.find((canvas) => this.fileOf(canvas) === path);
    }

    /** Obsidian opens a .canvas file with its own editor; shared ones open live. */
    openSharedFilesLive() {
        const plugin = this;
        const original = WorkspaceLeaf.prototype.setViewState;
        const patched = function (view, ...rest) {
            const live = view?.type === "canvas" && !view.state?.withoutLive && plugin.shared(view.state?.file);
            return original.call(this, live ? { ...view, type: LIVE_VIEW } : view, ...rest);
        };
        WorkspaceLeaf.prototype.setViewState = patched;
        this.register(() => {
            if (WorkspaceLeaf.prototype.setViewState === patched) {
                WorkspaceLeaf.prototype.setViewState = original;
            }
        });
    }

    /** A way back to live editing from Obsidian's own canvas. */
    offerLive() {
        for (const { view } of this.app.workspace.getLeavesOfType("canvas")) {
            const wanted = Boolean(this.shared(view.file?.path));
            const button = this.nativeButtons.get(view);
            if (wanted && !button) {
                const added = view.addAction("users", t("Collaborate live"), () => view.leaf.openFile(view.file));
                this.nativeButtons.set(view, added);
                this.register(() => added.remove());
            } else if (!wanted && button) {
                button.remove();
                this.nativeButtons.delete(view);
            }
        }
    }

    async refresh() {
        if (!this.odoo.linked) {
            return;
        }
        try {
            await this.findFolders();
            this.known = await this.odoo.call("canvases");
            this.app.saveLocalStorage(KNOWN, this.known);
            this.offerLive();
        } catch (error) {
            // Odoo is away: the canvases known last time stay usable as files.
            error.unlinked && new Notice(t("Link this vault to Odoo to open the canvas with the others."));
        }
    }

    async pick() {
        if (!this.odoo.linked) {
            return this.link();
        }
        await this.refresh();
        new CanvasPicker(this).open();
    }

    async link() {
        window.open(await this.odoo.startLink(this.app.vault.getName()));
        new Notice(t("Confirm in your browser, then come back here."));
    }

    async finishLink(code) {
        if (!this.odoo.verifier) {
            return new Notice(t("Start linking from the USL Canvas settings."));
        }
        try {
            await this.odoo.finishLink(code, Platform.isMacOS ? "Mac" : Platform.isWin ? "Windows" : "Linux");
        } catch (error) {
            return new Notice(error.message);
        }
        // Not known yet for the new key.
        this.known.uid = null;
        await this.refresh();
        // Shared canvases opened before linking are still in Obsidian's own editor.
        for (const { view } of this.app.workspace.getLeavesOfType("canvas")) {
            this.shared(view.file?.path) && view.leaf.openFile(view.file);
        }
        new Notice(t("Obsidian is linked to Odoo as %s.", this.known.user));
        this.linkChanged();
    }

    unlink() {
        this.odoo.unlink();
        this.linkChanged();
    }

    async setUrl(url) {
        this.settings.url = url.trim().replace(/\/+$/, "");
        this.known.uid = null;
        await this.saveData(this.settings);
        this.unlink();
    }

    linkChanged() {
        this.sendUnsent();
        this.tab.containerEl.isShown() && this.tab.display();
        this.app.workspace.getLeavesOfType(LIVE_VIEW).forEach(({ view }) => view.start?.());
    }
}
