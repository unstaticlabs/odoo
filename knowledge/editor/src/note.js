// One shared note: its text, on top of what every shared file has.
import { writeUpdate } from "y-protocols/sync";
import * as Y from "yjs";

import { KEPT, Live, LOCAL } from "./connection.js";
import { textChange } from "./model.js";

/**
 * All that this page wrote and the server has not confirmed is one row on the
 * device, replaced at each change. It has the change itself, and the text without
 * and with it: when the server lost the history of the note, it puts them
 * together with what the note says now.
 */
export class LiveNote extends Live {
    kind = "note";

    constructor(host, carried) {
        super(host, carried);
        this.text = this.doc.getText("text");
        // The note as others wrote it, without what still waits here: what this
        // person adds is never mixed with the words of somebody else.
        this.others = new Y.Doc();
        this.undo = new Y.UndoManager(this.text, { trackedOrigins: new Set([LOCAL]), captureTimeout: 400 });
        this.doc.on("update", (update, origin) => {
            if (origin === this) {
                Y.applyUpdate(this.others, update);
            } else if (origin !== KEPT) {
                this._wrote(update);
            }
        });
    }

    /** What this page wrote and the server has not confirmed. */
    _mine() {
        return this.pending.find(({ tab, epoch }) => tab === this.tab && epoch === this.epoch);
    }

    _wrote(update) {
        let mine = this._mine();
        if (!mine) {
            mine = { canvas: this.host.key, epoch: this.epoch, tab: this.tab, turn: this.turn++ };
            this.pending.push(mine);
        }
        mine.update = Y.encodeStateAsUpdate(this.doc, Y.encodeStateVector(this.others));
        mine.was = this.others.getText("text").toString();
        mine.now = this.text.toString();
        this._store("changes", mine);
        this._tell();
        if (this.answered) {
            this._write([mine], (encoder) => writeUpdate(encoder, update));
        }
    }

    _confirmed(count) {
        super._confirmed(count);
        if (!this._mine()) {
            Y.applyUpdate(this.others, Y.encodeStateAsUpdate(this.doc, Y.encodeStateVector(this.others)));
        }
    }

    /** A device that is slow writes the last one of several changes. */
    _store(store, item) {
        if (store !== "changes" || !item.canvas) {
            return super._store(store, item);
        }
        item.loose = item.stale = true;
        item.refused = false;
        item.row = item.writing ??= this._keepText(item, item.row);
    }

    async _keepText(item, known) {
        let row = await known;
        const offline = this.state.link !== "live";
        // Ask the browser not to clean this up when it runs short of space.
        offline && globalThis.navigator?.storage?.persist?.().catch(() => {});
        try {
            while (item.stale) {
                item.stale = false;
                const { canvas, epoch, tab, turn, update, was, now } = item;
                const kept = { canvas, kind: this.kind, epoch, tab, turn, update, was, now };
                row = await this.keep.put("changes", row === undefined ? kept : { ...kept, n: row }, offline);
            }
            item.loose = false;
        } catch {
            item.refused = true;
        }
        item.writing = null;
        // It takes things again.
        item.refused || this._storeAgain();
        this._tell();
        return row;
    }

    /** Written on a history that the server lost: it puts that together with the note, once. */
    _joined() {
        if (this.state.canWrite) {
            for (const change of this.pending.filter(({ epoch }) => epoch !== this.epoch)) {
                this._sendJson({ type: "merge", was: change.was, now: change.now });
                this._sentWith([change]);
            }
        }
    }

    end() {
        super.end();
        this.others.destroy();
    }

    /** What waits here, as [path, content]: the note as this person had it, then its images. */
    waitingFiles(name, folder = "") {
        const texts = [...new Set(this.pending.map(({ now }) => now))];
        const images = [...this.images.values()].map(({ path, file }) => [folder + path.split("/").at(-1), file]);
        return [...texts.map((text, at) => [`${folder}${name}${at ? ` ${at + 1}` : ""}.md`, text]), ...images];
    }

    /** What the note said in one of its versions. */
    async version(id) {
        return (await (await this._http(`history?version=${id}`)).json()).text;
    }

    /** The note says again what it said then. One undo brings everything back. */
    restore(text) {
        this.undo.stopCapturing();
        // The service first keeps the note as it is now among the versions.
        this._sendJson({ type: "replacing" });
        this.write(text);
        this.undo.stopCapturing();
    }

    /** What somebody else writes at the same time stays. */
    write(value) {
        const { at, remove, insert } = textChange(this.text.toString(), value);
        this.change(() => {
            remove && this.text.delete(at, remove);
            insert && this.text.insert(at, insert);
        });
    }

    /** A note writes the name of an image without its folder, also of one that waits here. */
    image(path, ...more) {
        const name = path.split("/").at(-1);
        return super.image([...this.images.keys()].find((kept) => kept.endsWith(`/${name}`)) || path, ...more);
    }

    /** The image is kept here and sent when the server answers. Gives its path. */
    addImage(file) {
        const path = this._keepImage(this._imageName(file), file);
        this._sendImages();
        return path;
    }
}
