// The board from afar. No browser moves hundreds of cards at once without a jolt, Firefox
// and Safari least of all: one drawing shows them instead, a little larger than the screen,
// and moves with the board as an image does. The cards stay on the page, and those
// under the pointer answer it: they are clicked, moved and written in as before. A finger
// moves the board, and a card once it is chosen.

import { readable } from "./fit.js";

/** Below this zoom, corners and shadows are too small to see. */
export const AFAR = 0.15;

/** The browser paints these cards itself, as the style sheet says: where somebody writes, and what somebody moves. */
const PAINTED = ".uk-shell-group, :has(.uk-editor, .uk-textarea), :focus-within:not(:focus), .uk-canvas:not([data-sketched=all]) .dragging";
/** What changes with each step of a zoom. */
const APART = ".uk-handle, .react-flow__resize-control";
/** The texts that become lines when they are too far to read, as the style sheet says. */
export const LINED = ".uk-p, .uk-li > div, blockquote, .uk-title, .uk-excerpt";
/** With more chosen cards, they move in the drawing too: Safari stops when it has hundreds to put over one. */
export const FEW = 20;

/** How much of the screen the drawing has more, on each side. */
const MARGIN = 0.25;
/** How much larger or smaller than it was made the drawing may look, while the board moves. */
const STRETCH = 1.5;

/** The part of the board to draw: the screen and its margins, starting on a whole pixel of the screen. */
export function partOf({ transform: [left, top, zoom], width, height }) {
    const [across, down] = [Math.ceil(width * MARGIN), Math.ceil(height * MARGIN)];
    return { x: (-left - across) / zoom, y: (-top - down) / zoom, zoom, width: Math.ceil(width) + 2 * across, height: Math.ceil(height) + 2 * down };
}

/** Whether a drawing of this part still does for what is on the screen. */
export function covers(part, { transform: [left, top, zoom], width, height }) {
    const size = zoom / part.zoom;
    const [x, y] = [-left / zoom, -top / zoom];
    return size < STRETCH && size > 1 / STRETCH && x >= part.x && y >= part.y && x + width / zoom <= part.x + part.width / part.zoom && y + height / zoom <= part.y + part.height / part.zoom;
}

/** Where an image goes in its card: all of it, or as much as fills the room. */
export function placed([x, y, width, height], fit, wide, high) {
    const scale = Math[fit === "cover" ? "max" : "min"](width / wide, height / high);
    const part = [Math.min(wide, width / scale), Math.min(high, height / scale)];
    const [w, h] = part.map((side) => side * scale);
    return [(wide - part[0]) / 2, (high - part[1]) / 2, ...part, x + (width - w) / 2, y + (height - h) / 2, w, h];
}

/** Gives the place of a box of the screen in its card. */
function inside(shell) {
    const frame = shell.getBoundingClientRect();
    const scale = shell.offsetWidth / frame.width;
    return (box) => [(box.left - frame.left) * scale, (box.top - frame.top) * scale, box.width * scale, box.height * scale];
}

/** The words of a text, line by line as the page breaks them, each with the place of its first letter. */
export function written(text, within) {
    const range = text.ownerDocument.createRange();
    const lines = [];
    const add = (said, from) => {
        const to = from + said.length;
        range.setStart(text, from);
        range.setEnd(text, to);
        const boxes = range.getClientRects();
        const letters = [...said];
        if (boxes.length > 1 && letters.length > 1) {
            // A long word on several lines.
            letters.reduce((at, letter) => (add(letter, at), at + letter.length), from);
        } else if (boxes.length) {
            const [x, y] = within(boxes[0]);
            const last = lines.at(-1);
            if (last && Math.abs(last.y - y) < 1 && from - last.to < 2) {
                last.said += (from > last.to ? " " : "") + said;
                last.to = to;
            } else {
                lines.push({ said, x, y, to });
            }
        }
    };
    for (const { 0: word, index } of text.data.matchAll(/\S+/g)) {
        add(word, index);
    }
    return lines;
}

/** What a card looks like, from the card on the page. `null` when the browser paints it. */
function read(shell) {
    const card = shell.querySelector(".uk-node");
    if (!card || shell.matches(PAINTED)) {
        return null;
    }
    const page = shell.ownerDocument;
    const look = page.defaultView.getComputedStyle(card);
    const place = new DOMMatrix(shell.style.transform);
    const [width, height] = [shell.offsetWidth, shell.offsetHeight];
    const within = inside(shell);
    const texts = [];
    const walk = page.createTreeWalker(card, NodeFilter.SHOW_TEXT);
    const range = page.createRange();
    for (let text; (text = walk.nextNode()); ) {
        const { color, font } = page.defaultView.getComputedStyle(text.parentElement);
        range.selectNode(text);
        const boxes = Array.from(range.getClientRects(), within);
        const bars = boxes.map(([x, y, w, h]) => [x, y + h * 0.3, w, h * 0.4]);
        let [holder, opacity] = [card, 1];
        for (let around = text.parentElement; around !== card; around = around.parentElement) {
            const style = page.defaultView.getComputedStyle(around);
            opacity *= style.opacity;
            holder === card && style.overflowX !== "visible" && (holder = around);
        }
        // The page cuts what is longer, such as the title of a link.
        const [left, top, wide, high] = within(holder.getBoundingClientRect());
        const room = boxes.some(([x, y, w, h]) => x + w > left + wide + 1 || y + h > top + high + 1) && [left, top, wide, high];
        const step = Number(text.parentElement.closest(LINED)?.closest("[data-step]")?.dataset.step) || Infinity;
        let lines;
        bars.length && texts.push({ color, font, opacity, step, bars, room, struck: Boolean(text.parentElement.closest("del")), lines: () => (lines ??= written(text, inside(shell))) });
    }
    const images = Array.from(card.querySelectorAll("img:not([hidden])"), (image) => ({ image, box: within(image.getBoundingClientRect()), fit: page.defaultView.getComputedStyle(image).objectFit }));
    const chips = Array.from(card.querySelectorAll(".uk-stage"), (chip) => ({
        box: within(chip.getBoundingClientRect()),
        fill: page.defaultView.getComputedStyle(chip).backgroundColor,
        opacity: Number(page.defaultView.getComputedStyle(chip.parentElement).opacity),
    }));
    const paths = Array.from(card.querySelectorAll(".uk-diamond path, .uk-stroke path:last-child"), (path) => {
        const { width: wide, height: high } = path.ownerSVGElement.viewBox.baseVal;
        const { fill, stroke, strokeWidth, vectorEffect } = page.defaultView.getComputedStyle(path);
        const size = new DOMMatrix([width / wide, 0, 0, height / high, 0, 0]);
        // Drawn larger, a line made by hand is thicker, and the frame of a shape is not.
        const fixed = vectorEffect === "non-scaling-stroke";
        const shape = new Path2D();
        shape.addPath(new Path2D(path.getAttribute("d")), fixed ? size : new DOMMatrix());
        return { shape, scale: fixed ? [1, 1] : [size.a, size.d], fill, stroke, thick: parseFloat(strokeWidth) };
    });
    return {
        shell, x: place.e, y: place.f, width, height, texts, chips, images, paths,
        level: Number(shell.style.zIndex),
        round: look.borderTopLeftRadius === "50%",
        fill: look.backgroundColor,
        stroke: look.borderTopColor,
        thick: parseFloat(look.borderTopWidth),
        opacity: Number(look.opacity),
        chosen: card.matches(".is-selected"),
    };
}

/** The card as it was read, at the place its shell has now. `null` when more than its place changed. */
export function movedTo(card, { style }) {
    if (`${card.width}px` !== style.width || `${card.height}px` !== style.height) {
        return null;
    }
    const { e: x, f: y } = new DOMMatrix(style.transform);
    return { ...card, x, y, level: Number(style.zIndex) };
}

const NONE = "rgba(0, 0, 0, 0)";

export function paint(pen, card, zoom) {
    const { x, y, width, height, fill, stroke, thick } = card;
    pen.globalAlpha = card.opacity;
    if (card.round) {
        pen.beginPath();
        pen.ellipse(x + width / 2, y + height / 2, Math.max(0, width - thick) / 2, Math.max(0, height - thick) / 2, 0, 0, 7);
    }
    if (fill !== NONE) {
        pen.fillStyle = fill;
        card.round ? pen.fill() : pen.fillRect(x, y, width, height);
    }
    if (thick && stroke !== NONE) {
        // The chosen cards are to be told from the others at any distance.
        const line = card.chosen ? Math.max(thick, 1.5 / zoom) : thick;
        if (card.round) {
            pen.strokeStyle = stroke;
            pen.lineWidth = line;
            pen.stroke();
        } else {
            // Not a stroke: Safari never draws one thinner than a pixel.
            pen.beginPath();
            pen.rect(x, y, width, height);
            pen.rect(x + line, y + line, width - 2 * line, height - 2 * line);
            pen.fillStyle = stroke;
            pen.fill("evenodd");
        }
    }
    if (card.paths.length) {
        for (const path of card.paths) {
            pen.save();
            pen.translate(x, y);
            pen.scale(...path.scale);
            pen.fillStyle = path.fill;
            path.fill === "none" || pen.fill(path.shape);
            pen.strokeStyle = path.stroke;
            pen.lineWidth = path.thick;
            pen.lineCap = pen.lineJoin = "round";
            pen.stroke(path.shape);
            pen.restore();
        }
    }
    for (const { image, fit, box } of card.images) {
        if (image.complete && image.naturalWidth) {
            const [fromX, fromY, wide, high, toX, toY, w, h] = placed(box, fit, image.naturalWidth, image.naturalHeight);
            pen.drawImage(image, fromX, fromY, wide, high, x + toX, y + toY, w, h);
        }
    }
    if (!card.texts.length) {
        return;
    }
    pen.save();
    pen.beginPath();
    pen.rect(x, y, width, height);
    pen.clip();
    pen.translate(x, y);
    for (const { box, fill: tint, opacity } of card.chips) {
        pen.globalAlpha = opacity * card.opacity;
        pen.fillStyle = tint;
        pen.fillRect(...box);
    }
    for (const { color, font, opacity, step, bars, room, struck, lines } of card.texts) {
        if (room) {
            pen.save();
            pen.beginPath();
            pen.rect(...room);
            pen.clip();
        }
        pen.fillStyle = color;
        if (readable(step, zoom)) {
            pen.globalAlpha = opacity * card.opacity;
            pen.font = font;
            const { fontBoundingBoxAscent: rise } = pen.measureText("");
            for (const line of lines()) {
                pen.fillText(line.said, line.x, line.y + rise);
                struck && pen.fillRect(line.x, line.y + rise * 0.7, pen.measureText(line.said).width, rise / 12);
            }
        } else {
            pen.globalAlpha = 0.3 * opacity * card.opacity;
            for (const bar of bars) {
                pen.fillRect(...bar);
            }
        }
        room && pen.restore();
    }
    pen.restore();
}

/** Draws the cards of `root` on `canvas`, and again when one of them changes. `last` is where the pointer already is. */
export function sketch(root, canvas, last) {
    const { body, defaultView: window } = root.ownerDocument;
    const nodes = root.querySelector(".react-flow__nodes");
    const pen = canvas.getContext("2d");
    const known = new Map();
    let [cards, view, part, drawn, frame, rest] = [[]];
    let stale = true;
    const draw = () => {
        if (stale) {
            stale = false;
            for (const shell of known.keys()) {
                shell.isConnected || known.delete(shell);
            }
            for (const shell of nodes.children) {
                known.has(shell) || known.set(shell, read(shell));
            }
            cards = [...known.values()].filter(Boolean).sort((a, b) => a.level - b.level);
        }
        part = partOf(view);
        drawn = view;
        const { x, y, zoom, width, height } = part;
        const dots = window.devicePixelRatio;
        const [wide, high] = [Math.round(width * dots), Math.round(height * dots)];
        if (canvas.width !== wide || canvas.height !== high) {
            [canvas.width, canvas.height] = [wide, high];
        }
        // It lies among the cards, over the arrows.
        canvas.style.cssText = `width: ${width}px; height: ${height}px; transform: translate(${x}px, ${y}px) scale(${1 / zoom})`;
        pen.setTransform(1, 0, 0, 1, 0, 0);
        pen.clearRect(0, 0, wide, high);
        pen.setTransform(zoom * dots, 0, 0, zoom * dots, -x * zoom * dots, -y * zoom * dots);
        for (const card of cards) {
            if (card.x < x + width / zoom && card.y < y + height / zoom && card.x + card.width > x && card.y + card.height > y) {
                paint(pen, card, zoom);
            }
        }
    };
    // Before the next frame, once for all that changes until then: images come by the hundred.
    const again = () => {
        frame ??= window.requestAnimationFrame(() => {
            frame = undefined;
            draw();
        });
    };
    let pointer = last;
    let under = [];
    const reach = (now) => {
        under.forEach((shell) => now.includes(shell) || shell.removeAttribute("data-under"));
        now.forEach((shell) => shell.setAttribute("data-under", ""));
        under = now;
    };
    const point = (at) => {
        const { left, top } = root.getBoundingClientRect();
        const [toX, toY, zoom] = view.transform;
        const [x, y] = [(at.x - left - toX) / zoom, (at.y - top - toY) / zoom];
        reach(cards.filter((card) => x >= card.x && y >= card.y && x <= card.x + card.width && y <= card.y + card.height).map((card) => card.shell));
    };
    let [tap, hovers] = [];
    // Some pens are over a card before they touch it, as a mouse is; the others are like a finger.
    const isOver = ({ type, pointerType, buttons }) => (pointerType === "pen" ? (hovers ||= type === "pointermove" && !buttons) : pointerType !== "touch");
    const follow = (event) => {
        const { type, clientX: x, clientY: y } = event;
        root.removeAttribute("data-keys");
        if (isOver(event)) {
            pointer = { x, y };
            point(pointer);
        } else if (type === "pointerdown") {
            // For the click of a tap, which comes after the finger leaves. What the finger moves is already decided.
            clearTimeout(tap);
            pointer = undefined;
            point({ x, y });
        }
    };
    const lift = (event) => {
        if (!isOver(event)) {
            pointer = undefined;
            tap = setTimeout(reach, 300, []);
        }
    };
    // Whoever goes from card to card with the keyboard finds them all.
    const press = ({ key }) => key === "Tab" && root.setAttribute("data-keys", "");
    const focus = ({ target }) => {
        known.delete(target.closest(".react-flow__node"));
        stale = true;
        again();
    };
    const watch = new window.MutationObserver((changes) => {
        const moving = new Set();
        for (const { target, attributeName } of changes) {
            const element = target.nodeType === 1 ? target : target.parentElement;
            if (element === body || element === root) {
                // Light or dark; many cards chosen, or few.
                known.clear();
            } else if (!element || element.closest(APART)) {
                continue;
            }
            const shell = element.closest(".react-flow__node");
            if (known.get(shell) === null && shell.matches(PAINTED)) {
                // It moves, and the drawing stays.
                continue;
            }
            if (element === shell && attributeName === "style" && known.get(shell)) {
                moving.add(shell);
                continue;
            }
            known.delete(shell);
            stale = true;
        }
        // A whole canvas may move at each frame: its cards look the same, and reading them takes long.
        for (const shell of moving) {
            const card = known.get(shell);
            const moved = card && movedTo(card, shell);
            moved ? known.set(shell, moved) : known.delete(shell);
            stale = true;
        }
        stale && again();
    });
    watch.observe(nodes, { subtree: true, childList: true, characterData: true, attributes: true, attributeFilter: ["class", "style", "src", "hidden", "d"] });
    watch.observe(body, { attributes: true, attributeFilter: ["class"] });
    watch.observe(root, { attributes: true, attributeFilter: ["data-sketched"] });
    const heard = [
        [nodes, again, ["load"]], [nodes, focus, ["focusin", "focusout"]], [body, press, ["keydown"]],
        [root, follow, ["pointermove", "pointerdown", "wheel"]], [root, lift, ["pointerup", "pointercancel"]],
    ];
    heard.forEach(([where, act, kinds]) => kinds.forEach((kind) => where.addEventListener(kind, act, true)));
    return {
        show(next) {
            view = next;
            part && covers(part, view) || draw();
            pointer && point(pointer);
            // Sharp as soon as the board stops.
            clearTimeout(rest);
            rest = setTimeout(() => drawn === view || draw(), 120);
        },
        stop() {
            watch.disconnect();
            window.cancelAnimationFrame(frame);
            clearTimeout(rest);
            clearTimeout(tap);
            heard.forEach(([where, act, kinds]) => kinds.forEach((kind) => where.removeEventListener(kind, act, true)));
            reach([]);
            root.removeAttribute("data-keys");
        },
    };
}
