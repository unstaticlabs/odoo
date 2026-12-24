// An image of the space, from an embed or a Markdown image.
import { WidgetType } from "@codemirror/view";

import { decoded, dimensions, isImage, wikilink } from "./links.js";
import { context } from "./state.js";

/** The image a node writes: null when it writes something else, false when the host has no such image. */
export function picture(node, read, { lookups }) {
    let path, alias;
    if (node.name !== "WikiLink" && node.name !== "Image") return null;
    if (node.name === "WikiLink") {
        const link = wikilink(read(node.from, node.to));
        if (!link.embed || !isImage(link.note)) return null;
        [path, alias] = [link.note, link.alias];
    } else {
        const url = node.node.getChild("URL");
        path = url && decoded(read(url.from, url.to).replace(/^<(.*)>$/, "$1"));
        if (!path || /^[a-z][a-z\d+.-]*:/i.test(path) || !isImage(path)) return null;
        const marks = node.node.getChildren("LinkMark");
        alias = read(marks[0].to, marks[1].from);
    }
    lookups.load(path);
    const found = lookups.image(path);
    if (found === null) return false;
    return new ImageWidget(path, found?.url, dimensions(alias));
}

export class ImageWidget extends WidgetType {
    constructor(path, url, { alt, width, height }) {
        super();
        Object.assign(this, { path, url, alt, width, height });
    }
    eq(other) {
        return ["path", "url", "alt", "width", "height"].every((key) => other[key] === this[key]);
    }
    draw(lookups, view) {
        const image = document.createElement("img");
        image.className = "un-image";
        image.alt = this.alt || this.path.split("/").at(-1).replace(/\.\w+$/, "");
        image.draggable = false;
        const known = lookups?.size(this.path);
        const width = this.width || known?.width;
        const height = this.height || (known && Math.round((width * known.height) / known.width));
        if (width) image.width = width;
        if (height) image.height = height;
        if (this.url) image.src = this.url;
        image.addEventListener("load", () => {
            lookups?.measured(this.path, image.naturalWidth, image.naturalHeight);
            view?.requestMeasure();
        });
        return image;
    }
    toDOM(view) { return this.draw(view.state.facet(context).lookups, view); }
    ignoreEvent() { return false; }
}
