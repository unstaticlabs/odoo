// Links to Odoo records in the notes of the vault: each shows the record as it is in Odoo now.
// The files keep their ordinary links.
import { MarkdownRenderChild, MarkdownView, editorLivePreviewField } from "obsidian";

import { linkedRecords } from "../../editor/src/linkedRecords.jsx";
import { recordKey } from "../../editor/src/model.js";
import { drawRecord, dropRecord, recordPreview, together } from "../../editor/src/recordLinks.js";
import { t } from "./words.js";

/** As many as Odoo takes in one call. */
const MOST = 100;

/** Whether a link is all that its line says, outside of lists and tables. */
function alone(link) {
    const ends = (side) => {
        let next = link[side];
        while (next?.nodeType === Node.TEXT_NODE && !next.data.trim()) {
            next = next[side];
        }
        return !next || next.nodeName === "BR";
    };
    return link.parentElement?.nodeName === "P" && !link.closest("li, td, th") && ends("previousSibling") && ends("nextSibling");
}

export class NoteRecords {
    constructor(plugin) {
        this.plugin = plugin;
        this.places = new Set();
        this.update();
        plugin.registerMarkdownPostProcessor((element, context) => this.show(element, context));
        plugin.registerEditorExtension(recordPreview(() => this.shown, (state) => state.field(editorLivePreviewField, false)));
        plugin.register(() => this.close());
    }

    /** In the reading view, and in what the editor shows as it reads, such as a table. */
    show(element, context) {
        for (const link of this.shown ? element.querySelectorAll("a[href]") : []) {
            if (this.shown.isRecord(link.getAttribute("href"))) {
                const place = { link, inline: !alone(link) };
                this.draw(place);
                const child = new MarkdownRenderChild(place.drawn);
                child.onunload = () => {
                    dropRecord(place.drawn);
                    this.places.delete(place);
                };
                this.places.add(place);
                context.addChild(child);
            }
        }
    }

    draw(place) {
        const { link, inline } = place;
        place.drawn = this.shown.draw({ url: link.getAttribute("href"), name: link.textContent, inline });
        link.replaceWith(place.drawn);
    }

    /** The links are back where records were. */
    close() {
        this.shown?.close();
        this.shown = null;
        this.places.forEach(({ link, drawn }) => drawn.replaceWith(link));
    }

    /** After a change of person or of Odoo: nothing that one could read shows to the next one. */
    update() {
        const { plugin } = this;
        const { uid, sites, write, canvases } = plugin.known;
        const now = plugin.odoo.linked && uid ? JSON.stringify([plugin.settings.url, uid, sites, write, canvases[0]?.id]) : null;
        if (now === (this.now ?? null)) {
            return;
        }
        this.now = now;
        this.close();
        if (now) {
            this.shown = this.drawing(linkedRecords(this.host()));
            this.places.forEach((place) => this.shown.isRecord(place.link.getAttribute("href")) && this.draw(place));
        }
        const { workspace } = plugin.app;
        if (workspace.layoutReady) {
            workspace.updateOptions();
            workspace.iterateAllLeaves(({ view }) => view instanceof MarkdownView && view.previewMode.rerender(true));
        }
    }

    drawing(records) {
        return {
            ...records,
            draw: (link, resized) => {
                const element = drawRecord(link, records, resized);
                element.classList.add("usl-record", "uk-canvas", "uk-page");
                return element;
            },
        };
    }

    host() {
        const { odoo, settings, known } = this.plugin;
        const addresses = new Map();
        const readLinks = together(async (urls) => {
            const found = new Map();
            try {
                for (let at = 0; at < urls.length; at += MOST) {
                    const some = urls.slice(at, at + MOST);
                    (await odoo.call("links", { urls: some })).forEach((record, index) => {
                        found.set(some[index], record);
                        record && addresses.set(recordKey(record), some[index]);
                    });
                }
            } finally {
                // The key may have ended meanwhile.
                this.update();
            }
            return found;
        });
        const [canvas] = known.canvases;
        return {
            lang: t.lang(),
            sites: [...new Set([settings.url, ...(known.sites || [])])],
            isLinked: () => odoo.linked,
            // People are looked for through a shared canvas.
            canWrite: Boolean(known.write && canvas),
            choices: this.plugin.choices(),
            readLinks,
            readRecords: async (refs) => (await readLinks(refs.map((ref) => addresses.get(recordKey(ref))))).filter(Boolean),
            searchPeople: (query) => odoo.canvas(canvas.id, "search_people", query),
            openRecord: async ({ url }) => window.open(url),
        };
    }
}
