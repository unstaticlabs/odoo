// The views of notes and canvases: cards are Odoo's own Kanban; "Folders" and "Side by side"
// keep the list in sight and open the files next to it.
import { Component, onMounted, onWillUnmount, useEffect, useRef, useState } from "@odoo/owl";
import { browser } from "@web/core/browser/browser";
import { router } from "@web/core/browser/router";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { useModel } from "@web/model/model";
import { makeActiveField } from "@web/model/relational_model/utils";
import { useSetupAction } from "@web/search/action_hook";
import { CogMenu } from "@web/search/cog_menu/cog_menu";
import { Layout } from "@web/search/layout";
import { SearchBar } from "@web/search/search_bar/search_bar";
import { useSearchBarToggler } from "@web/search/search_bar/search_bar_toggler";
import { formatPercentage } from "@web/views/fields/formatters";
import { kanbanView } from "@web/views/kanban/kanban_view";
import { KanbanController } from "@web/views/kanban/kanban_controller";
import { standardViewProps } from "@web/views/standard_view_props";

import { useOpenPage } from "../file/file_action";
import { FileSheet, pageOf } from "../file/file_sheet";
import { FilesModel, isSearch } from "./files_model";
import { NewFile } from "./new_file";

const LIST = ["name", "kind", "place", "project_id"];
const FOUND = [...LIST, "excerpt", "relevance", "by_meaning"];
// Enough for a list on the screen. The rest comes with "Show more".
const LIMIT = 500;
/** The least width of a note on the screen, and the one of a note that shows only its name. */
const WIDE = 460;
const SPINE = 44;
const CLOSED = "usl_knowledge/closed_folders";

/** The list alone needs little of each file: their texts are read only to show what a search found. */
class ListModel extends FilesModel {
    _getNextConfig(config, params) {
        const next = super._getNextConfig(config, { ...params, groupBy: [] });
        const names = isSearch(next.domain) ? FOUND : LIST;
        return { ...next, activeFields: Object.fromEntries(names.map((name) => [name, makeActiveField()])) };
    }
}

class NotesController extends Component {
    static template = "usl_knowledge.NotesView";
    static components = { CogMenu, FileSheet, Layout, NewFile, SearchBar };
    static props = { ...standardViewProps };

    setup() {
        this.notification = useService("notification");
        this.ui = useService("ui");
        this.openPage = useOpenPage();
        this.searchBarToggler = useSearchBarToggler();
        this.sheets = useRef("sheets");
        const { resModel, fields, globalState } = this.props;
        this.model = useState(
            useModel(ListModel, {
                config: { resModel, fields, activeFields: {}, openGroupsByDefault: true },
                defaultOrderBy: this.order,
                limit: LIMIT,
            })
        );
        const named = String(router.current.notes || "").split("-").map(Number).filter(Boolean);
        const stack = (named.length ? named : globalState?.usl_notes || []).slice(this.stacks ? 0 : -1);
        this.state = useState({ stack, first: stack.length, width: 0, closed: this.readClosed() });
        /** What a file was opened with, such as the heading to show. */
        this.how = {};
        useSetupAction({ getGlobalState: () => ({ usl_notes: [...this.state.stack] }) });
        let move = router.replaceState;
        useEffect(
            (stack) => {
                // Once Odoo has written its own address. Then each file is a step for the Back button.
                const timer = browser.setTimeout(() => {
                    move({ notes: stack || undefined }, { sync: true });
                    move = router.pushState;
                });
                return () => browser.clearTimeout(timer);
            },
            () => [this.state.stack.join("-")]
        );
        const observer = new ResizeObserver(([{ contentRect }]) => (this.state.width = contentRect.width));
        onMounted(() => observer.observe(this.sheets.el));
        onWillUnmount(() => observer.disconnect());
    }

    // -- the list -------------------------------------------------------------

    get files() {
        return this.model.root.records.map(({ resId, data }) => ({ id: resId, ...data }));
    }

    get searching() {
        return isSearch(this.props.domain);
    }

    get hasMore() {
        return this.model.root.count > this.model.root.records.length;
    }

    showMore() {
        return this.model.root.load({ limit: this.model.root.limit + LIMIT });
    }

    percent(value) {
        return formatPercentage(value, { digits: [16, 0] });
    }

    reload() {
        return this.model.load();
    }

    // -- the files next to it -------------------------------------------------

    /** Whether a file opens next to the one that leads to it, or in its place. */
    get stacks() {
        return false;
    }

    /** The files that are not on the screen show their name only. */
    get shown() {
        const { stack, first, width } = this.state;
        const room = this.ui.isSmall ? 1 : Math.min(stack.length, Math.max(1, Math.floor((width - stack.length * SPINE) / (WIDE - SPINE))));
        const start = Math.max(0, Math.min(first, stack.length - room));
        return stack.map((id, at) => ({ id, at, isShown: at >= start && at < start + room, ...this.how[id] }));
    }

    isOpen(id) {
        return this.state.stack.includes(id);
    }

    nameOf(id) {
        return this.how[id]?.name || this.files.find((file) => file.id === id)?.name;
    }

    /** `from` is the place of the file that leads to this one; none for the list. */
    open(file, { newTab, heading, isNew } = {}, from = -1) {
        if (newTab) {
            return browser.open(pageOf(file, heading), "_blank");
        }
        const { state } = this;
        const at = state.stack.indexOf(file.id);
        const known = this.how[file.id];
        this.how[file.id] = { name: file.name || known?.name, heading, isNew };
        if (at >= 0) {
            state.first = from >= 0 ? Math.min(at, from) : at;
            // The same file again at another heading: shown once more, from there.
            this.how[file.id].turn = heading ? (known?.turn || 0) + 1 : known?.turn;
            this.render();
        } else {
            state.stack = [...(this.stacks ? state.stack.slice(0, from + 1) : []), file.id];
            state.first = Math.max(0, state.stack.length - 2);
        }
        isNew && this.reload();
    }

    onPick(event, file) {
        this.open(file, { newTab: event.ctrlKey || event.metaKey });
    }

    show(at) {
        this.state.first = at;
    }

    close(id, message) {
        this.state.stack = this.state.stack.filter((one) => one !== id);
        delete this.how[id];
        if (message !== undefined) {
            message && this.notification.add(message, { type: "warning" });
            this.reload();
        }
    }

    back() {
        this.state.stack = this.state.stack.slice(0, -1);
    }

    get backName() {
        return this.nameOf(this.state.stack.at(-2)) || this.env.config.getDisplayName();
    }

    onChange(id, { name }) {
        this.how[id] = { ...this.how[id], name };
        this.reload();
    }

    /** The project of a new file: the one of this page, or of the file that is open. */
    get newIn() {
        const { files } = this;
        const last = files.find(({ id }) => id === this.state.stack.at(-1));
        const [first] = files;
        const alone = first && files.every(({ project_id }) => project_id.id === first.project_id.id);
        return this.props.context.default_project_id || (last || (alone ? first : null))?.project_id.id;
    }

    // -- folders --------------------------------------------------------------

    readClosed() {
        try {
            return JSON.parse(browser.localStorage.getItem(CLOSED)) || {};
        } catch {
            return {};
        }
    }

    toggle(key) {
        this.state.closed = { ...this.state.closed, [key]: !this.state.closed[key] };
        browser.localStorage.setItem(CLOSED, JSON.stringify(this.state.closed));
    }
}

export class ColumnsController extends NotesController {
    get order() {
        return [{ name: "changed_at", asc: false }, { name: "id", asc: false }];
    }

    get stacks() {
        return true;
    }

    get rows() {
        return this.files.map((file) => ({ file, level: 0 }));
    }
}

export class FoldersController extends NotesController {
    get order() {
        return [{ name: "project_id", asc: true }, { name: "place", asc: true }, { name: "name", asc: true }];
    }

    /** The folders and the files as lines, without what is in a closed folder. */
    get rows() {
        const { files } = this;
        if (this.searching) {
            return files.map((file) => ({ file, level: 0 }));
        }
        const root = { folders: new Map(), files: [] };
        const alone = new Set(files.map(({ project_id }) => project_id.id)).size < 2;
        for (const file of files) {
            const { id, display_name: name } = file.project_id;
            let folder = root;
            const parts = (file.place || "").split("/").filter(Boolean).map((part) => [part, part]);
            for (const [key, title] of alone ? parts : [[String(id), name], ...parts]) {
                const above = folder;
                folder = above.folders.get(key) || { key: `${above.key || id}/${key}`, name: title, folders: new Map(), files: [] };
                above.folders.set(key, folder);
            }
            folder.files.push(file);
        }
        const { compare } = new Intl.Collator(undefined, { numeric: true, sensitivity: "base" });
        const byName = (one, other) => compare(one.name, other.name);
        const lines = (folder, level) => [
            ...folder.files.sort(byName).map((file) => ({ file, level })),
            ...[...folder.folders.values()].sort(byName).flatMap((inner) => {
                const closed = this.state.closed[inner.key];
                return [{ folder: inner, level, closed }, ...(closed ? [] : lines(inner, level + 1))];
            }),
        ];
        return lines(root, 0);
    }
}

export class CardsController extends KanbanController {
    static components = { ...KanbanController.components, NewFile };

    setup() {
        super.setup();
        this.openPage = useOpenPage();
    }

    get newIn() {
        const { records, groups } = this.model.root;
        const projects = new Set((groups ? groups.flatMap(({ list }) => list.records) : records).map(({ data }) => data.project_id.id));
        return this.props.context.default_project_id || (projects.size === 1 && [...projects][0]);
    }
}

const views = registry.category("views");
const searchMenuTypes = ["filter", "favorite"];
views.add("usl_folders", { type: "usl_folders", searchMenuTypes, Controller: FoldersController });
views.add("usl_columns", { type: "usl_columns", searchMenuTypes, Controller: ColumnsController });
views.add("usl_knowledge_cards", { ...kanbanView, Controller: CardsController, Model: FilesModel, buttonTemplate: "usl_knowledge.CardsButtons" });
