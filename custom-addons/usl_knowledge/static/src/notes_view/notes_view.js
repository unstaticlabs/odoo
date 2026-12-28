// The views of notes and canvases: cards are Odoo's own Kanban; "Folders" shows a file next to the
// list, and "Side by side" stacks them in one strip that scrolls.
import { Component, onWillStart, onWillUpdateProps, useEffect, useRef, useState } from "@odoo/owl";
import { browser } from "@web/core/browser/browser";
import { router } from "@web/core/browser/router";
import { useHotkey } from "@web/core/hotkeys/hotkey_hook";
import { getActiveHotkey } from "@web/core/hotkeys/hotkey_service";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { useDebounced, useThrottleForAnimation } from "@web/core/utils/timing";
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

import { idsOf, openIn, useOpenPage } from "../file/file_action";
import { FileSheet, pageOf } from "../file/file_sheet";
import { FILES } from "../file/live_files";
import { FilesModel, isSearch } from "./files_model";
import { NewFile } from "./new_file";

const LIST = ["name", "kind", "place", "project_id"];
const FOUND = [...LIST, "excerpt", "relevance", "by_meaning", "is_plan"];
// Enough for a list on the screen. The rest comes with "Show more".
const LIMIT = 500;
/** When less of a file shows, its name takes the place of its text. */
const LEAST = 90;
/** The widths of a name on a side. */
const [NARROW, SPINE] = [24, 40];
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
        this.orm = useService("orm");
        this.ui = useService("ui");
        this.openPage = useOpenPage();
        this.searchBarToggler = useSearchBarToggler();
        this.strip = useRef("strip");
        const { resModel, fields, globalState } = this.props;
        this.model = useState(
            useModel(ListModel, {
                config: { resModel, fields, activeFields: {}, openGroupsByDefault: true },
                defaultOrderBy: this.order,
                limit: LIMIT,
            })
        );
        const { stack, note } = openIn(globalState) || { stack: idsOf(router.current.notes), note: router.current.note };
        /** `note` is the file one reads now, among those that are open. `lists`: on a phone, the list hides them. */
        this.state = useState({ stack, note: stack.includes(note) ? note : stack.at(-1), asked: {}, seen: {}, near: {}, lists: false, closed: this.readClosed() });
        /** What a file was opened with, such as the heading to show. */
        this.how = {};
        useSetupAction({ getGlobalState: () => ({ usl_notes: { stack: [...this.state.stack], note: this.state.note } }) });
        this.props.updateActionState?.(this.address);
        onWillStart(async () => {
            // The list may not have them all, and only their name shows when they are out of sight.
            const named = stack.length ? await this.orm.searchRead(FILES, [["id", "in", stack]], ["name"]) : [];
            named.forEach(({ id, name }) => (this.how[id] = { name }));
        });
        // Each file is a step for the Back button. Going to one that is open is none.
        useEffect(
            () => {
                const { address } = this;
                this.stacks && address.notes === String(router.current.notes ?? "") && router.replaceState(address, { sync: true });
                this.props.updateActionState?.(address);
            },
            () => [this.state.stack.join("-"), this.state.note]
        );
        this.passed = 0;
        this.lookSoon = useThrottleForAnimation(() => this.look());
        this.settle = useDebounced(() => this.settled(), 150);
        useEffect(
            () => {
                const observer = new ResizeObserver(() => this.look());
                observer.observe(this.strip.el);
                return () => observer.disconnect();
            },
            () => [this.state.stack.join("-"), this.ui.isSmall]
        );
        this.behavior = "instant";
        useEffect(
            () => {
                this.show(this.state.note, this.behavior);
                this.behavior = undefined;
            },
            () => [this.state.asked]
        );
        onWillUpdateProps(({ domain }) => {
            // What a search finds is in the list. On a phone, it comes in the place of the files.
            if (JSON.stringify(domain) !== JSON.stringify(this.props.domain)) {
                this.state.lists = this.ui.isSmall;
                this.ui.isSmall || this.scrollTo(0);
            }
        });
        for (const [hotkey, step] of [["alt+p", -1], ["alt+n", 1]]) {
            const next = () => this.stacks && this.state.stack[this.state.stack.indexOf(this.state.note) + step];
            useHotkey(hotkey, () => this.goTo(next(), ".cm-content[contenteditable=true]"), { bypassEditableProtection: true, isAvailable: () => Boolean(next()) });
        }
    }

    get address() {
        const { stack, note } = this.state;
        return { notes: stack.join("-") || undefined, note: note === stack.at(-1) ? undefined : note };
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

    /** A file starts when it is about to show, then stays: what is written in it goes on out of sight. */
    get sheets() {
        const { stack, note, seen, near } = this.state;
        // One without a name is gone: it starts at once, to say so.
        const starts = (id) => id === note || seen[id] || !this.nameOf(id);
        return (this.stacks ? stack : stack.filter((id) => id === note)).map((id) => ({ id, starts: starts(id), isNear: near[id], ...this.how[id] }));
    }

    /** On a phone, the list and the files take turns. */
    get hidesList() {
        const { stack, lists } = this.state;
        return this.ui.isSmall && stack.length > 0 && !lists;
    }

    get hidesSheets() {
        return this.ui.isSmall && this.state.lists;
    }

    isOpen(id) {
        return this.stacks ? this.state.stack.includes(id) : this.state.note === id;
    }

    nameOf(id) {
        return this.how[id]?.name || this.files.find((file) => file.id === id)?.name;
    }

    /** `from` is the file that leads to this one; none for the list. */
    open(file, { newTab, heading, isNew, isMade } = {}, from) {
        if (newTab) {
            return browser.open(pageOf(file, heading), "_blank");
        }
        if (file.is_plan) {
            // The plan of a project is its Canvas view, not one more file here.
            return this.orm.call(FILES, "action_open", [[file.id]]).then((action) => this.env.services.action.doAction(action));
        }
        const { state } = this;
        const { stack } = state;
        const known = this.how[file.id];
        this.how[file.id] = { name: file.name || known?.name, heading, isNew };
        if (stack.includes(file.id)) {
            // The same file again at another heading: shown once more, from there.
            this.how[file.id].turn = heading ? (known?.turn || 0) + 1 : known?.turn;
        } else if (this.stacks) {
            // What was open after the file with the link leaves.
            state.stack = [...(from ? stack.slice(0, stack.indexOf(from) + 1) : stack), file.id];
        } else {
            state.stack = stack.length ? stack.map((id) => (id === state.note ? file.id : id)) : [file.id];
        }
        this.read(file.id);
        (isNew || isMade) && this.reload();
    }

    /** Shows a file that is open. */
    read(id) {
        const { state } = this;
        if (state.lists) {
            this.behavior = "instant";
        }
        Object.assign(state, { note: id, asked: {}, lists: false });
    }

    onPick(event, file) {
        this.open(file, { newTab: event.ctrlKey || event.metaKey });
    }

    close(id, message) {
        const { state } = this;
        const at = state.stack.indexOf(id);
        state.stack = state.stack.filter((one) => one !== id);
        if (state.note === id) {
            state.note = state.stack[at] || state.stack.at(-1);
        }
        delete this.how[id];
        if (message !== undefined) {
            message && this.notification.add(message, { type: "warning" });
            this.reload();
        }
    }

    /** On a phone: leaves the list for the file one was reading, or closes this file and what came after it. */
    back() {
        const { state } = this;
        if (state.lists) {
            return this.read(state.note);
        }
        state.stack = state.stack.slice(0, state.stack.indexOf(state.note));
        state.note = state.stack.at(-1);
    }

    get backName() {
        const { stack, note, lists } = this.state;
        return this.nameOf(lists ? note : stack[stack.indexOf(note) - 1]) || this.env.config.getDisplayName();
    }

    onChange(id, { name }) {
        this.how[id] = { ...this.how[id], name };
        this.reload();
    }

    /** The project of a new file: the one of this page, or of the file that is open. */
    get newIn() {
        const { files } = this;
        const last = files.find(({ id }) => id === this.state.note);
        const [first] = files;
        const alone = first && files.every(({ project_id }) => project_id.id === first.project_id.id);
        return this.props.context.default_project_id || (last || (alone ? first : null))?.project_id.id;
    }

    // -- the strip ------------------------------------------------------------

    get columns() {
        return [...this.strip.el.firstElementChild.children];
    }

    /**
     * The names on both sides: how wide, how many, and after which file they start at a place of the
     * scroll. The first one is always the list. When they do not all fit, the nearest files keep
     * theirs, as many on each side.
     */
    get names() {
        const { clientWidth, scrollWidth } = this.strip.el;
        const last = this.columns.length - 1;
        const room = this.ui.isSmall ? 0 : clientWidth - this.columns[last].offsetWidth;
        const count = Math.min(last, Math.floor(room / NARROW));
        const from = (left) => Math.min(Math.max(Math.round((last * left) / (scrollWidth - clientWidth || 1) - count / 2), 0), last - count);
        return { width: count ? Math.min(SPINE, room / count) : 0, count, from };
    }

    /** Whether each column shows its text, or only its name on a side. */
    look() {
        const { columns, names, state } = this;
        const from = names.from(this.strip.el.scrollLeft);
        for (const [name, value] of Object.entries({ "--spine": `${names.width}px`, "--names": names.count, "--from": from })) {
            this.strip.el.style.setProperty(name, value);
        }
        columns.forEach((column, at) => column.classList.toggle("o_usl_far", at > 0 && (at <= from || at > from + names.count)));
        const strip = this.strip.el.getBoundingClientRect();
        const boxes = columns.map((column) => column.getBoundingClientRect());
        const shows = boxes.map(({ left, right }, at) => Math.min(right, strip.right, boxes[at + 1]?.left ?? right) - Math.max(left, strip.left) >= LEAST);
        columns.forEach((column, at) => column.classList.toggle("o_usl_covered", !shows[at]));
        const { scrollLeft } = this.strip.el;
        if (Math.abs(scrollLeft - this.passed) < LEAST) {
            // Those that show, and the next ones on each side. Not those that only pass by.
            columns.forEach(({ dataset: { id } }, at) => {
                if (id) {
                    state.near[id] = Boolean(shows[at - 1] || shows[at] || shows[at + 1]);
                    state.seen[id] ||= state.near[id];
                }
            });
        }
        this.passed = scrollLeft;
    }

    /** Scrolls to a file no more than what shows the whole of it. */
    show(id, behavior) {
        const { columns } = this;
        const at = columns.findIndex(({ dataset }) => dataset.id === String(id));
        if (!this.stacks || at < 0) {
            return;
        }
        const widths = columns.map((column) => column.getBoundingClientRect().width);
        const start = widths.slice(0, at).reduce((sum, width) => sum + width, 0);
        const { clientWidth, scrollLeft } = this.strip.el;
        const { width, count, from } = this.names;
        let left = scrollLeft;
        // The names that show on each side depend on the place it goes to: a few turns find it.
        for (let turn = 0; turn < 5; turn++) {
            const before = Math.min(Math.max(at - from(left), 1), count);
            left = Math.max(start + widths[at] + (count - before) * width - clientWidth, Math.min(scrollLeft, start - before * width));
        }
        this.scrollTo(left, behavior);
    }

    /** Smooth, but for most of a long way: from the first file to the twentieth would take a second and a half. */
    scrollTo(left, behavior) {
        const { el } = this.strip;
        const way = left - el.scrollLeft;
        if (Math.abs(way) > 2 * el.clientWidth) {
            el.scrollTo({ left: left - Math.sign(way) * el.clientWidth, behavior: "instant" });
        }
        el.scrollTo({ left, behavior });
    }

    /** `text` says what takes the focus in it. */
    goTo(id, text) {
        this.state.note = id;
        this.show(id);
        const column = this.columns.find(({ dataset }) => dataset.id === String(id));
        // Out of sight, it would not take the focus.
        column.classList.remove("o_usl_covered");
        const place = (text && column.querySelector(text)) || column.querySelector(".o_usl_file_root");
        // Before it has started, at least nothing goes to the one that one leaves.
        place ? place.focus({ preventScroll: true }) : document.activeElement.blur();
    }

    goToList() {
        this.scrollTo(0);
        this.columns[0].focus({ preventScroll: true });
    }

    onScroll() {
        this.lookSoon();
        this.settle();
    }

    /** After a scroll, the file one reads is one that shows. */
    async settled() {
        this.look();
        const { scrollLeft } = this.strip.el;
        // On a busy computer, a smooth one can stop on its way: it goes on in the next frame.
        await new Promise((resolve) => browser.requestAnimationFrame(resolve));
        if (this.hidesSheets || this.strip.el?.scrollLeft !== scrollLeft) {
            return;
        }
        const { note, stack } = this.state;
        const shown = this.columns.filter(({ dataset, classList }) => dataset.id && !classList.contains("o_usl_covered")).map(({ dataset }) => Number(dataset.id));
        if (shown.length && !shown.includes(note)) {
            this.state.note = stack.indexOf(shown[0]) > stack.indexOf(note) ? shown[0] : shown.at(-1);
        }
    }

    /** A click or the focus in a file: it is the one that one reads. */
    onReach({ target }, id) {
        if (!target.closest(".o_usl_spine")) {
            this.state.note = id;
        }
    }

    /** What is written in a file out of sight brings it back, as in any long text. */
    onKeydown(event) {
        const sheet = event.target.closest(".o_usl_sheet:not(:has(> .o_usl_spine:focus))");
        // Not with a modifier alone, a shortcut of Odoo or a copy: they write nothing.
        if (sheet && !/^(shift|alt.*|control(\+shift|\+c)?)$/.test(getActiveHotkey(event))) {
            this.state.note = Number(sheet.dataset.id);
            // At once: the editor also scrolls to its cursor, which would stop a smooth one.
            this.show(sheet.dataset.id, "instant");
        }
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
