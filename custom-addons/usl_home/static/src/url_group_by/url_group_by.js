import { patch } from "@web/core/utils/patch";
import { SearchModel } from "@web/search/search_model";
import { DEFAULT_INTERVAL, INTERVAL_OPTIONS } from "@web/search/utils/dates";

/**
 * The grouping of an address, as the search of every view reads it.
 *
 * The core search loads the property definitions before it reads a grouping by a property, for
 * every view. So the checks below load with every view too: a list or a kanban opened on a fresh
 * page must refuse a grouping that is not well formed, as a graph or a pivot does.
 */

export function parseJSON(text, fallback) {
    try {
        return JSON.parse(text) ?? fallback;
    } catch {
        return fallback;
    }
}

export const listOf = (check) => (value, ...args) =>
    Array.isArray(value) && value.every((item) => check(item, ...args));

patch(SearchModel.prototype, {
    /**
     * The search activates a date grouping without checking its interval, and its facet breaks.
     * It ignores a date property without interval: the menu gives it its default one. A date
     * field without interval stays as written, as the pivot reads it, and the core gets the
     * original text whenever nothing is added, so it still reports a text that does not parse.
     * It drops an interval on a property that is not a date and still reports success. And it
     * sends the server a property that the menu does not offer, which the server refuses.
     */
    _createUrlGroupBy(urlGroupBy, urlApplyStatus) {
        const specs = parseJSON(urlGroupBy, []);
        const items = Object.values(this.searchItems);
        // The search offers no group for some properties (html, separator): the server refuses them.
        // Read the type of the property, not its group: the task board adds none before this.
        const isOffered = (name) => {
            const field = this.searchViewFields[name];
            return !field?.relatedPropertyField || !["html", "separator"].includes(field.type);
        };
        const isDateOrField = (name) =>
            items.every((i) => !i.isProperty || i.fieldName !== name || i.type === "dateGroupBy");
        const isKnown = (spec) =>
            typeof spec === "string" &&
            isOffered(spec.split(":")[0]) &&
            (!spec.includes(":") ||
                (Object.hasOwn(INTERVAL_OPTIONS, spec.split(":")[1]) &&
                    isDateOrField(spec.split(":")[0])));
        if (!listOf(isKnown)(specs)) {
            urlApplyStatus.anyErrors = true; // as for an unknown field
            return;
        }
        const withInterval = (spec) => {
            const item = items.find(
                (i) => i.isProperty && i.type === "dateGroupBy" && i.fieldName === spec
            );
            return item ? `${spec}:${item.defaultIntervalId || DEFAULT_INTERVAL}` : spec;
        };
        const mapped = specs.map(withInterval);
        const changed = mapped.some((spec, index) => spec !== specs[index]);
        return super._createUrlGroupBy(
            changed ? JSON.stringify(mapped) : urlGroupBy,
            urlApplyStatus
        );
    },
});
