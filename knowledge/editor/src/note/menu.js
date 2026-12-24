/** A short list of actions: `items` is [{ name, run }], a string starts a group. */
export function menu(label, items, close) {
    const list = document.createElement("div");
    list.className = "un-menu";
    list.setAttribute("role", "menu");
    list.setAttribute("aria-label", label);
    for (const item of items) {
        const row = document.createElement(typeof item === "string" ? "div" : "button");
        row.textContent = item.name ?? item;
        if (item.run) {
            row.type = "button";
            row.tabIndex = -1;
            row.setAttribute("role", "menuitem");
            row.addEventListener("click", item.run);
        } else row.className = "un-group";
        list.append(row);
    }
    // The note keeps its selection.
    list.addEventListener("mousedown", (event) => event.preventDefault());
    list.addEventListener("keydown", (event) => {
        const rows = [...list.querySelectorAll("button")];
        const at = rows.indexOf(list.ownerDocument.activeElement);
        const next = { ArrowDown: at + 1, ArrowUp: at - 1, Home: 0, End: -1 }[event.key];
        if (next !== undefined) rows.at(next % rows.length).focus();
        else if (event.key === "Escape") close();
        else return;
        event.preventDefault();
        event.stopPropagation();
    });
    return list;
}
