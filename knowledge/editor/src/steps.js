// Undo over several files at once (plan.js). Each file has its own UndoManager. A step holds
// what one gesture of this person left in them, as { part, item }, and what else it did, as
// { undo, redo }: functions that say whether they changed something.
export class Steps {
    done = [];
    undone = [];
    // Set while one gesture changes several files, and while undo() or redo() does.
    gesture = null;
    replay = null;

    /** `parts()` gives the files that are open; `hold(action)` shows what an action changes once. */
    constructor(parts, hold) {
        Object.assign(this, { parts, hold });
    }

    watch(part) {
        const did = ({ stackItem: item }) => this.did({ part, item });
        part.live.undo.on("stack-item-added", did);
        // More of what this person did last, such as another letter.
        part.live.undo.on("stack-item-updated", did);
    }

    did(entry) {
        if (this.replay) {
            this.replay.push(entry);
            return;
        }
        const goesOn = (step) => step?.some(({ item }) => item && item === entry.item);
        let step = this.gesture?.step;
        if (!step) {
            step = goesOn(this.done.at(-1)) ? this.done.at(-1) : [];
            this.done.includes(step) || this.done.push(step);
        }
        if (this.gesture) {
            this.gesture.step = step;
        }
        goesOn(step) || step.push(entry);
        for (const { live } of this.parts().filter((part) => part !== entry.part)) {
            // What this person does there next comes after this.
            live.undo.stopCapturing();
            this.undone.length && live.undo.clear(false, true);
        }
        this.undone = [];
    }

    /** All that happens meanwhile is one step. */
    together(action) {
        if (this.gesture) {
            return action();
        }
        this.gesture = {};
        try {
            return action();
        } finally {
            this.gesture = null;
        }
    }

    stopCapturing() {
        this.parts().forEach(({ live }) => live.undo.stopCapturing());
    }

    /** Whether undo or redo made this change of a text. */
    has(origin) {
        return this.parts().some(({ live }) => live.undo === origin);
    }

    undo() {
        this.hold(() => this._play("done", "undone", "undo"));
    }

    redo() {
        this.hold(() => this._play("undone", "done", "redo"));
    }

    _play(from, to, act) {
        this.stopCapturing();
        for (let step = this[from].pop(); step; step = this[from].pop()) {
            const made = (this.replay = []);
            try {
                for (const entry of step.toReversed()) {
                    entry.item ? this._only(entry, act) : entry[act]() && made.push(entry);
                }
            } finally {
                this.replay = null;
            }
            if (made.length) {
                this[to].push(made);
                return;
            }
            // Somebody else changed all of it since: the one before.
        }
    }

    /** This item alone: when it changes nothing any more, a manager goes on with the one before. */
    _only({ part, item }, act) {
        const [manager, stack] = [part.live.undo, `${act}Stack`];
        const others = manager[stack].filter((one) => one !== item);
        if (others.length < manager[stack].length) {
            manager[stack] = [item];
            manager[act]();
            manager[stack] = others;
        }
    }

    /** What was done in this file cannot be undone any more. `gone`: nor what came from it or went there. */
    forget(part, gone) {
        const stays = (entry) => (entry.item ? entry.part !== part : !gone || !entry.keys?.has(part.key));
        for (const name of ["done", "undone"]) {
            this[name] = this[name].map((step) => step.filter(stays)).filter((step) => step.length);
        }
    }
}
