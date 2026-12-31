// What the host knows about the links and images of a note, asked once for all
// that shows, and kept while the editor lives.
// By note and version: two of them may give one name to two images.
const sizes = new Map();

export function lookups(host, answered) {
    const sized = (path) => `${host.shows}\n${path}`;
    const notes = new Map();
    const images = new Map();
    const wanted = new Set();
    let retry = new Set();
    let timer = null;
    let closed = false;
    // An image that was missing may have arrived: from someone who was offline, or with the network.
    const stop = host.onImages?.((arrived) => {
        const name = (path) => path.split("/").at(-1);
        for (const [path, image] of images) if (!image?.url && (!arrived || name(arrived) === name(path))) images.delete(path);
        answered();
    });

    async function ask() {
        timer = null;
        const names = [...wanted];
        wanted.clear();
        // Without an answer a name stays unknown, and is not asked again on each key.
        for (const name of names) if (!notes.has(name)) notes.set(name, undefined);
        const found = await Promise.resolve(host.resolve?.(names)).catch(() => null);
        if (closed || !found) return;
        for (const name of names) notes.set(name, found[name] ?? null);
        answered();
    }

    return {
        /** { id, name }, null when the note does not exist, undefined while nobody knows. */
        note(name) {
            if (!notes.has(name) || retry.delete(name)) {
                wanted.add(name);
                timer ??= setTimeout(ask, 80);
            }
            return notes.get(name);
        },
        /** A note that was missing may exist by now. */
        again() {
            retry = new Set([...notes].filter(([, note]) => !note).map(([name]) => name));
        },
        /** { url } once read, null when there is no such image, undefined before. */
        image: (path) => (images.get(path)?.asked ? undefined : images.get(path)),
        load(path) {
            if (images.has(path)) return;
            const asking = { asked: true };
            images.set(path, asking);
            // The host says null for no such image, and undefined when it could not tell.
            Promise.resolve(host.image ? host.image(path) : null).catch(() => undefined).then((blob) => {
                if (closed || images.get(path) !== asking) return;
                if (blob === undefined) {
                    setTimeout(() => !closed && images.get(path) === asking && (images.delete(path), answered()), 10000);
                    return;
                }
                images.set(path, blob && { url: URL.createObjectURL(blob) });
                answered();
            });
        },
        size: (path) => sizes.get(sized(path)),
        measured: (path, width, height) => sizes.set(sized(path), { width, height }),
        close() {
            closed = true;
            stop?.();
            clearTimeout(timer);
            for (const image of images.values()) if (image?.url) URL.revokeObjectURL(image.url);
        },
    };
}
