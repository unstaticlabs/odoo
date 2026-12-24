// A picture of a part of the canvas, drawn by the browser from what is on screen:
// a copy of the cards goes in an SVG, each with the style it has here.

/** The sharpest size that every browser can draw and other apps can open. */
export const pictureScale = (width, height) => Math.min(4, 12000 / Math.max(width, height), Math.sqrt(40e6 / (width * height)));

const ROOM = 24;
/** What is there to work on the canvas, not to look at. */
const TOOLS = "[hidden], .uk-handle, .uk-editor, .uk-cursor, .uk-mismatch, .uk-hint, .uk-edge-label.is-empty, .react-flow__resize-control, .react-flow__edge-interaction, .react-flow__connectionline";
/** Changes nothing in a still picture, or repeats a property under another name. */
const USELESS = /^(outline|transition|animation|cursor|pointer-events|scroll|overscroll|will-change|-webkit-user|user-select|(block|inline)-size$|(min|max)-(block|inline)|(inset|margin|padding|border)-(block|inline|start|end))/;

const wait = (ms) => new Promise((done) => setTimeout(done, ms));

/** Waits until nothing is left, as long as something still arrives: a large board takes its time on a slow network. */
export async function settled(left, failed, patience) {
    let [least, end] = [Infinity, 0];
    for (let now; (now = left()); await wait(50)) {
        if (failed()) {
            return false;
        }
        if (now < least) {
            [least, end] = [now, Date.now() + patience];
        } else if (Date.now() > end) {
            return false;
        }
    }
    return true;
}

/** Every card of the picture is drawn, with its image and its arrows, and none looks selected. */
async function drawn(root, nodes, edges) {
    const missing = (kind, ids) => {
        const there = new Set(Array.from(root.querySelectorAll(kind), (element) => element.dataset.id));
        return [...ids].filter((id) => !there.has(id)).length;
    };
    const images = (which) => [...root.querySelectorAll(`.react-flow__node ${which}`)].filter((element) => nodes.has(element.closest(".react-flow__node").dataset.id)).length;
    const picked = () => root.querySelectorAll(".react-flow__node .is-selected, .react-flow__edge.selected").length;
    await settled(() => missing(".react-flow__node", nodes) + missing(".react-flow__edge", edges) + picked(), () => false, 10000);
    // A picture without one of its images, or with a blurred one, is worse than none.
    if (!(await settled(() => images("[aria-busy=true]"), () => images("[data-failed]"), 30000))) {
        throw new Error("Some images have not arrived");
    }
    // The text of a new card takes its size just before it is painted.
    await Promise.race([new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done))), wait(500)]);
}

/** An address that works inside a picture; nothing when the site keeps its image to itself. */
async function embedded(source) {
    try {
        const answer = await fetch(source, { referrerPolicy: "no-referrer" });
        const blob = answer.ok && (await answer.blob());
        return blob && (await new Promise((done, fail) => {
            const reader = new FileReader();
            reader.onload = () => done(reader.result);
            reader.onerror = fail;
            reader.readAsDataURL(blob);
        }));
    } catch {
        return null;
    }
}

/** Writes on a copy the style its original has, without what a browser does anyway. */
function stylist(page) {
    const shelf = page.body.appendChild(page.createElement("div"));
    shelf.style.cssText = "all: initial; position: fixed; width: 0; height: 0; overflow: hidden";
    const shadow = shelf.attachShadow({ mode: "open" });
    const plain = new Map();
    const read = (style, names) => new Map(names.map((name) => [name, style.getPropertyValue(name)]));
    let names;
    return {
        style(element, copy, above) {
            const computed = page.defaultView.getComputedStyle(element);
            names ??= Array.from(computed).filter((name) => !USELESS.test(name));
            const kind = `${element.namespaceURI} ${element.localName}`;
            if (!plain.has(kind)) {
                const sample = shadow.appendChild(page.createElementNS(element.namespaceURI, element.localName));
                plain.set(kind, read(page.defaultView.getComputedStyle(sample), names));
            }
            const [values, usual] = [read(computed, names), plain.get(kind)];
            const own = names.filter((name) => values.get(name) !== usual.get(name) || (above && values.get(name) !== above.get(name)));
            copy.setAttribute("style", own.map((name) => `${name}:${values.get(name)}`).join(";"));
            return values;
        },
        done: () => shelf.remove(),
    };
}

/** A picture that is being made goes on the clipboard. */
export async function copyPicture(making, { host, t, element }) {
    const { ClipboardItem, navigator } = element.ownerDocument.defaultView;
    try {
        // The browser allows this only at once after the click or the key.
        await navigator.clipboard.write([new ClipboardItem({ "image/png": making })]);
        host.notify(t("Copied as PNG"), "success");
    } catch (error) {
        console.error(error);
        host.notify(t("The picture could not be copied."));
    }
}

/** Or in a file with this name. */
export async function savePicture(making, { host, t, element, name }) {
    try {
        const link = element.ownerDocument.createElement("a");
        link.href = URL.createObjectURL(await making);
        link.download = `${(name || "").replace(/[\\/:*?"<>|\s]+/g, " ").trim() || "canvas"}.png`;
        link.click();
        setTimeout(() => URL.revokeObjectURL(link.href), 60000);
    } catch (error) {
        console.error(error);
        host.notify(t("The picture could not be made."));
    }
}

/**
 * A PNG of these cards and arrows. `root` is the canvas on the page, where all of
 * them are about to be drawn.
 */
export async function picture(root, { nodes, edges }) {
    await drawn(root, nodes, edges);
    const page = root.ownerDocument;
    const view = root.querySelector(".react-flow__viewport");
    const wanted = (element) => {
        const part = element.closest(".react-flow__node, .react-flow__edge, [data-edge]");
        return element.matches(TOOLS) ? false : !part || (part.matches(".react-flow__node") ? nodes.has(part.dataset.id) : edges.has(part.dataset.edge || part.dataset.id));
    };
    const images = new Map();
    for (const { src } of [...view.querySelectorAll("img")].filter(wanted)) {
        images.has(src) || images.set(src, embedded(src));
    }
    for (const [source, address] of images) {
        images.set(source, await address);
    }

    // From here to the end of the copy nothing else runs: the page stays as it is.
    const origin = view.getBoundingClientRect();
    const zoom = new DOMMatrix(page.defaultView.getComputedStyle(view).transform).a;
    const area = { left: Infinity, top: Infinity, right: -Infinity, bottom: -Infinity };
    for (const element of view.querySelectorAll(".uk-node, .uk-group-label, .react-flow__edge-path, [data-edge]")) {
        if (wanted(element)) {
            const box = element.getBoundingClientRect();
            area.left = Math.min(area.left, (box.left - origin.left) / zoom);
            area.top = Math.min(area.top, (box.top - origin.top) / zoom);
            area.right = Math.max(area.right, (box.right - origin.left) / zoom);
            area.bottom = Math.max(area.bottom, (box.bottom - origin.top) / zoom);
        }
    }
    const [x, y] = [area.left - ROOM, area.top - ROOM].map(Math.floor);
    const [width, height] = [Math.ceil(area.right + ROOM - x), Math.ceil(area.bottom + ROOM - y)];
    const styles = stylist(page);
    const copyOf = (element, above) => {
        const copy = element.cloneNode(false);
        const values = styles.style(element, copy, above);
        if (element.localName === "img") {
            copy.removeAttribute("loading");
            const address = images.get(element.src);
            address ? copy.setAttribute("src", address) : copy.removeAttribute("src");
            copy.removeAttribute("alt");
        }
        for (const child of element.childNodes) {
            if (child.nodeType === Node.TEXT_NODE) {
                copy.append(child.data);
            } else if (child.nodeType === Node.ELEMENT_NODE && wanted(child)) {
                copy.append(copyOf(child, values));
            }
        }
        return copy;
    };
    let copy;
    try {
        copy = copyOf(view);
    } finally {
        styles.done();
    }
    copy.style.transform = `translate(${-x}px, ${-y}px)`;
    const scale = pictureScale(width, height);
    const [wide, high] = [width, height].map((side) => Math.round(side * scale));
    // Some notes hold characters that XML refuses.
    const content = new XMLSerializer().serializeToString(copy).toWellFormed().replace(/[\0-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]/g, "");
    const drawing = `<svg xmlns="http://www.w3.org/2000/svg" width="${wide}" height="${high}" viewBox="0 0 ${width} ${height}"><foreignObject width="${width}" height="${height}">${content}</foreignObject></svg>`;

    const image = page.createElement("img");
    image.src = `data:image/svg+xml;charset=utf-8,${encodeURIComponent(drawing)}`;
    await image.decode();
    const canvas = page.createElement("canvas");
    [canvas.width, canvas.height] = [wide, high];
    const pen = canvas.getContext("2d");
    pen.fillStyle = page.defaultView.getComputedStyle(root).backgroundColor;
    pen.fillRect(0, 0, wide, high);
    pen.drawImage(image, 0, 0, wide, high);
    return new Promise((done, fail) => canvas.toBlob((blob) => (blob ? done(blob) : fail(new Error("picture"))), "image/png"));
}
