// The tasks of a project on its plan (plan.js), in columns as Odoo lists them. The places of
// the cards come from the list: nobody moves them by hand, except to another column.
import { block } from "./frames.js";
import { asks, columnAt, moved, putBack } from "./map.js";
import { COLUMN, HOME, RECORD, TASKS, center } from "./model.js";

export const TASK = "project.task";
/** After this long, Odoo is asked again when it did not answer. */
const PAUSE = 15000;
const nameOf = (key) => `${TASKS}:${key}`;

export class Tasks {
    key = TASKS;
    columns = [];
    // The tasks of each column, named as in map.js.
    ids = {};
    // The columns that show all their tasks.
    whole = new Set();
    since = false;
    // When each task last changed, by the answers of Odoo.
    dates = {};
    frame = null;
    free = null;
    // Odoo answered, or did not: the plan does not wait for it.
    known = false;
    loaded = false;
    turn = 0;
    asked = 0;
    // Let go in another column: they stay where they are in it when Odoo answers.
    dropped = [];
    made = new Map();

    /** `tell` is called when what this shows changed. */
    constructor(host, tell) {
        Object.assign(this, { host, tell });
        this.leave = host.choices.follow(() => (cards) => {
            cards.filter(({ id, since }) => since > (this.dates[id] || "")).forEach(({ id, since }) => (this.dates[id] = since));
            cards.length && this.refresh();
        });
        this.refresh();
    }

    /** Asks Odoo again, once it has what this person chose. */
    async refresh() {
        const turn = ++this.turn;
        this.asked = Date.now();
        clearTimeout(this.later);
        const groupBy = this.host.groupBy();
        const found = (await this.host.choices.send().catch(() => false)) && (await this.host.load(groupBy).catch(() => null));
        if (turn !== this.turn || this.left) {
            return;
        }
        this.known = true;
        if (found) {
            const { columns, movable, since } = found;
            const ids = Object.fromEntries(columns.map((column) => [nameOf(column.key), column.ids]));
            Object.assign(this, { groupBy, columns, movable, since, loaded: true, ids: putBack(ids, this.ids, this.dropped), dropped: [] });
        } else {
            this.later = setTimeout(() => this.refresh(), PAUSE);
        }
        this._changed();
    }

    /** At most once a second: several messages come for one change. */
    soon() {
        clearTimeout(this.later);
        this.later = setTimeout(() => this.refresh(), Math.max(0, this.asked + 1000 - Date.now()));
    }

    more(key) {
        this.whole.add(key);
        this._changed();
    }

    _changed() {
        this.seen = null;
        this.tell();
    }

    end() {
        this.left = true;
        clearTimeout(this.later);
        this.leave();
    }

    /** What the block shows with its corner there. */
    view(at) {
        if (String(this.seen?.at) !== String(at)) {
            this.seen = { at, ...this.show(at, this.made) };
        }
        return this.seen;
    }

    show(at, made = new Map()) {
        const { frame, columns } = block(this.columns.map((column) => ({ ...column, ids: this.ids[nameOf(column.key)] || [] })), this.whole, at);
        // The same object each time: the page compares them.
        const kept = (node) => {
            const text = JSON.stringify([node, node[COLUMN]]);
            made.get(node.id)?.text === text || made.set(node.id, { text, node });
            return made.get(node.id).node;
        };
        const nodes = columns.map(({ key, value, title, count, more, x, y, width, height }) =>
            kept({ id: `${TASKS}/${key}`, type: "group", label: title, x, y, width, height, [HOME]: TASKS, [COLUMN]: { key, value, title, count, more } })
        );
        const cards = new Map();
        for (const column of columns) {
            for (const { id, ...place } of column.cards) {
                // A task with two assignees is in two columns.
                const shown = cards.has(`task-${id}`) ? `task-${id}/${column.key}` : `task-${id}`;
                cards.set(shown, { id, column });
                nodes.push(kept({ id: shown, type: "text", [RECORD]: { model: TASK, id }, ...place, [HOME]: TASKS }));
            }
        }
        return { frame, columns, cards, nodes };
    }

    /** The column that would take this card there, when it is another one. */
    columnFor(shown, there) {
        const { frame, columns, cards } = this.seen;
        const column = this.movable && columnAt({ ...frame, columns }, center(there));
        return column && column.key !== cards.get(shown)?.column.key ? column : null;
    }

    /** A card let go there: what puts its task in that column, and back, as a step of undo. */
    drop(shown, there, record) {
        const to = this.columnFor(shown, there);
        if (!to) {
            return null;
        }
        const { column: from } = this.seen.cards.get(shown);
        const { groupBy } = this;
        const point = { x: center(there).x - to.x, y: center(there).y - to.y };
        const choices = asks(record, groupBy, from, to).filter(({ seen, value }) => seen !== value);
        const back = choices.map((choice) => ({ ...choice, seen: choice.value, value: choice.seen, label: from.title }));
        // In other columns since, the task goes back all the same: the next list shows it.
        const go = (choices, from, to) => () => (groupBy === this.groupBy ? this._choose(record.id, choices, from, to, point) : this._ask(choices));
        return { undo: go(back, to, from), redo: go(choices, from, to) };
    }

    /** A choice goes from the last change that this page knows of, also when it is made again much later. */
    _ask(all) {
        const { choices } = this.host;
        const latest = ({ id, since }) => [since, this.since?.[id], this.dates[id]].filter(Boolean).sort().at(-1);
        choices.keep(all.map((choice) => ({ ...choice, since: latest(choice) })));
        choices.send();
        return true;
    }

    /** Shown at once, then sent. When Odoo refuses, the list it gives next puts the card back. */
    _choose(id, choices, from, to, point) {
        // An answer on its way is from before.
        this.turn++;
        const next = moved({ zones: [{ id: TASKS, columns: this.columns }], columns: this.ids }, TASKS, id, from.key, to.key, point);
        [this.columns, this.ids] = [next.zones[0].columns, next.columns];
        this.dropped.push([id, nameOf(to.key)]);
        this._changed();
        return this._ask(choices);
    }
}
