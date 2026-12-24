// What the host knows about the links and images of a note, asked once for all
// that shows, and kept while the editor lives.
const sizes = new Map();

export function lookups(host, answered) {
    const notes = new Map();
    const images = new Map();
    const wanted = new Set();
    let retry = new Set();
    let timer = null;
    let closed = false;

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
        image: (path) => images.get(path),
        load(path) {
            if (images.has(path)) return;
            images.set(path, undefined);
            Promise.resolve(host.image?.(path)).catch(() => null).then((blob) => {
                if (closed) return;
                images.set(path, blob ? { url: URL.createObjectURL(blob) } : null);
                answered();
            });
        },
        size: (path) => sizes.get(path),
        measured: (path, width, height) => sizes.set(path, { width, height }),
        close() {
            closed = true;
            clearTimeout(timer);
            for (const image of images.values()) if (image) URL.revokeObjectURL(image.url);
        },
    };
}
