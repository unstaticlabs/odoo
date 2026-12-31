import { useBus } from "@web/core/utils/hooks";
import { patch } from "@web/core/utils/patch";
import { SearchModel } from "@web/search/search_model";
import { DEFAULT_INTERVAL, INTERVAL_OPTIONS } from "@web/search/utils/dates";
import { getGroupBy } from "@web/search/utils/group_by";
import { GROUPABLE_TYPES } from "@web/search/utils/misc";
import { GraphController } from "@web/views/graph/graph_controller";
import { GraphModel } from "@web/views/graph/graph_model";
import { PivotController } from "@web/views/pivot/pivot_controller";
import { computeReportMeasures, processMeasure } from "@web/views/utils";

import { onMounted, onPatched } from "@odoo/owl";

/**
 * The address of a graph or a pivot shows what is on screen.
 *
 * The rows of the table or the groups of the chart are the `groupBy` of the address. The other
 * settings (measures, type of chart, order, columns) are its `viewContext`, under the names that
 * a favorite uses. Only what differs from the defaults of the action is written, so a view that
 * shows its defaults keeps a plain address.
 *
 * The settings of an address are used for the first load only: a later search must not bring them
 * back over what the person chose since, even when that search starts before the first load ends.
 */

const ROWS = { graph: "graph_groupbys", pivot: "pivot_row_groupby" };

function same(a, b) {
    return JSON.stringify(a ?? null) === JSON.stringify(b ?? null);
}

function parseJSON(text, fallback) {
    try {
        return JSON.parse(text) ?? fallback;
    } catch {
        return fallback;
    }
}

//-----------------------------------------------------------------------------
// Reading an address
//-----------------------------------------------------------------------------

function isGroupBy(spec, fields) {
    try {
        const { fieldName } = getGroupBy(spec, fields);
        if (fieldName.includes(".")) {
            return fields[fieldName.split(".")[0]]?.type === "properties";
        }
        const { groupable, type } = fields[fieldName];
        return fieldName !== "id" && Boolean(groupable) && GROUPABLE_TYPES.includes(type);
    } catch {
        return false;
    }
}

/**
 * A pivot loads the definition of the properties it shows. Until then, the type of a property is
 * unknown, and its interval ("properties.due:month") can only be checked by itself.
 */
function isPivotGroupBy(spec, fields) {
    if (isGroupBy(spec, fields)) {
        return true;
    }
    try {
        const { fieldName } = getGroupBy(spec);
        return !fields[fieldName] && isGroupBy(fieldName, fields);
    } catch {
        return false;
    }
}

const isBoolean = (value) => typeof value === "boolean";
const isMeasure = (value, fields, declared) =>
    typeof value === "string" &&
    Object.hasOwn(computeReportMeasures(fields, {}, declared), processMeasure(value));
const listOf = (check) => (value, ...args) =>
    Array.isArray(value) && value.every((item) => check(item, ...args));

/** A view or its action can count the values of a field that is not a number, like an order. */
function declaredMeasures({ viewArch }, context, fields) {
    const nodes = viewArch?.querySelectorAll("field[type='measure'], field[operator]") || [];
    return [
        ...[...nodes].map((node) => node.getAttribute("name")),
        ...[context.graph_measure, context.pivot_measures].flat().filter(Boolean).map(processMeasure),
    ].filter((name) => Object.hasOwn(fields, name));
}

/** `fields` holds only the fields that this user can read. */
const SETTINGS = {
    graph: {
        graph_mode: (value) => ["bar", "line", "pie"].includes(value),
        graph_measure: isMeasure,
        graph_order: (value) => [null, "ASC", "DESC"].includes(value),
        graph_stacked: isBoolean,
        graph_cumulated: isBoolean,
        graph_groupbys: listOf(isGroupBy),
    },
    pivot: {
        pivot_measures: listOf(isMeasure),
        pivot_column_groupby: listOf(isPivotGroupBy),
        pivot_row_groupby: listOf(isPivotGroupBy),
    },
};

/** The settings of an address that this view can apply, and whether some were left out. */
function readSettings(viewContext, config, globalContext, fields) {
    const { viewType } = config;
    const checks = SETTINGS[viewType];
    const settings = {};
    let anyErrors = false;
    if (viewContext && checks) {
        const declared = declaredMeasures(config, globalContext, fields);
        const values = parseJSON(viewContext, null);
        anyErrors = typeof values !== "object" || !values;
        for (const [key, value] of Object.entries(anyErrors ? {} : values)) {
            if (Object.hasOwn(checks, key) && checks[key](value, fields, declared)) {
                settings[key] = value;
            } else {
                anyErrors = true;
            }
        }
    }
    return { settings, anyErrors };
}

patch(SearchModel.prototype, {
    async load(config) {
        this.pendingViewContext = config.urlState?.viewContext;
        this.readsURL = !config.state; // a restored search comes back from its saved state
        return super.load(...arguments);
    },

    /** The settings of the view succeed or fail with the shared filters, in the same message. */
    _createUrlFilter(urlDomain, urlApplyStatus) {
        super._createUrlFilter(...arguments);
        const { settings, anyErrors } = readSettings(
            this.pendingViewContext,
            this.env.config,
            this.globalContext,
            this.searchViewFields
        );
        this.pendingViewContext = undefined;
        urlApplyStatus.anySuccess ||= Object.keys(settings).length > 0;
        urlApplyStatus.anyErrors ||= anyErrors;
    },

    /**
     * The search activates a date grouping without checking its interval, and its facet breaks.
     * It ignores a date property without interval: the menu gives it its default one. A date
     * field without interval stays as written, as the pivot reads it, and the core gets the
     * original text whenever nothing is added, so it still reports a text that does not parse.
     * It drops an interval on a property that is not a date and still reports success.
     */
    _createUrlGroupBy(urlGroupBy, urlApplyStatus) {
        const specs = parseJSON(urlGroupBy, []);
        const items = Object.values(this.searchItems);
        const isDateOrField = (name) =>
            items.every((i) => !i.isProperty || i.fieldName !== name || i.type === "dateGroupBy");
        const isKnown = (spec) =>
            typeof spec === "string" &&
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

    /** An address with settings alone shows a view without filters: the default ones stay out. */
    _activateDefaultSearchItems() {
        const { viewType } = this.env.config;
        if (this.pendingViewContext && viewType in SETTINGS && this._tryApplySharedFilters()) {
            return;
        }
        return super._activateDefaultSearchItems(...arguments);
    },

    getURLState() {
        return { ...super.getURLState(), ...this.reportURLState };
    },
});

//-----------------------------------------------------------------------------
// Writing the address
//-----------------------------------------------------------------------------

/**
 * The groups of a chart, as its model computes them: "create_date" is "create_date:month", and
 * only the finest interval of a date is kept.
 */
function specs(groupBys, fields) {
    if (groupBys.some((gb) => typeof gb === "string" && !isGroupBy(gb, fields))) {
        return groupBys.map((gb) => gb.spec ?? gb); // the model cannot compute these
    }
    const metaData = { fields, groupBy: groupBys };
    GraphModel.prototype._normalize(metaData);
    return metaData.groupBy.map((gb) => gb.spec);
}

/** The default filters of the action are all removed: a plain address would bring them back. */
function isWithoutDefaultFilters({ query, searchItems }) {
    const isDefault = (item) => item.isDefault && item.type !== "favorite";
    return (
        Object.values(searchItems).some(isDefault) &&
        !query.some(({ searchItemId }) => isDefault(searchItems[searchItemId]))
    );
}

/** What the view shows, in the terms of a favorite. */
const READ = {
    graph({ fields, groupBy, measure, mode, order, stacked, cumulated }) {
        return {
            graph_measure: processMeasure(measure),
            graph_mode: mode,
            graph_order: order ?? null,
            graph_stacked: stacked,
            graph_cumulated: cumulated,
            graph_groupbys: specs(groupBy, fields),
        };
    },
    pivot(metaData) {
        const { activeMeasures, rowGroupBys, colGroupBys } = metaData;
        const { expandedRowGroupBys = [], expandedColGroupBys = [] } = metaData;
        return {
            pivot_measures: processMeasure(activeMeasures),
            pivot_column_groupby: [...colGroupBys, ...expandedColGroupBys],
            pivot_row_groupby: [...rowGroupBys, ...expandedRowGroupBys],
        };
    },
};

function useReportLink(viewType, controller) {
    const { model, props } = controller;
    const { searchModel } = controller.env;
    if (!props.updateActionState || !searchModel) {
        return; // not the view of an action: it has no address
    }
    const rowsKey = ROWS[viewType];
    const keys = Object.keys(SETTINGS[viewType]);
    const { fields } = model.metaData;

    // Kept with the view, whose own defaults are lost once it was left and restored.
    model.metaData.linkDefaults ??= READ[viewType](model.metaData);
    const { linkDefaults } = model.metaData;

    const { viewContext, groupBy: urlGroupBy } = props.urlState || {};
    const { settings } = readSettings(
        viewContext,
        controller.env.config,
        searchModel.globalContext,
        fields
    );
    // The search gives a date property without interval its default one; a field stays as written.
    const withSearchInterval = (spec) =>
        (typeof spec === "string" &&
            spec.includes(".") &&
            searchModel.groupBy.find((gb) => gb.startsWith(`${spec}:`))) ||
        spec;
    const parsedRows = parseJSON(urlGroupBy, []);
    const urlRows = Array.isArray(parsedRows) ? parsedRows.map(withSearchInterval) : parsedRows;
    // A search that read the URL loads the property definitions first: a property it did not
    // apply is deleted or unreadable, and its rows would only bring the message back at each
    // refresh. A restored search did not read the URL, so it refused nothing.
    const isApplied = (spec) =>
        !searchModel.readsURL ||
        !spec.split(":")[0].includes(".") ||
        searchModel.groupBy.includes(spec);
    if (
        viewType === "pivot" &&
        urlRows.length &&
        listOf(isPivotGroupBy)(urlRows, fields) &&
        urlRows.every(isApplied)
    ) {
        settings[rowsKey] = urlRows; // else the default rows of the action win at the first load
    }

    const searchKey = ({ domain, context, groupBy }) => JSON.stringify([domain, context, groupBy]);
    const firstSearch = searchKey(props);

    /**
     * The settings of the address win over the context of the search that comes with it. Until a
     * first load ends, they only complete another search: what that one asks for wins.
     */
    function withSettings(search) {
        if (searchKey(search) === firstSearch) {
            return { ...search.context, ...settings };
        }
        const context = { ...settings, ...search.context };
        if (viewType === "pivot" && search.groupBy.length) {
            context[rowsKey] = search.groupBy; // else the default rows of the action win
        }
        return context;
    }

    // A view with sample data loads the same search twice.
    const load = model.load;
    const firstContexts = new WeakMap();
    let loading, loaded;
    model.load = async function (searchParams) {
        if (!loaded && !firstContexts.has(searchParams)) {
            firstContexts.set(searchParams, withSettings(searchParams));
        }
        loading = searchParams;
        const context = firstContexts.get(searchParams);
        const params = context ? { ...searchParams, context } : searchParams;
        const result = await load.call(this, params);
        if (this.searchParams === params) {
            // The graph reads this context again at each new measure: a choice made since must win.
            this.searchParams = searchParams;
        }
        loaded = searchParams;
        return result;
    };

    /** What the view will show once the current search is loaded, as the models compute it. */
    function expected() {
        const { context, groupBy } = searchModel;
        const given = loaded ? context : withSettings(searchModel);
        const shown = READ[viewType](model.metaData);
        for (const key of keys) {
            if (key === rowsKey) {
                continue;
            }
            if (given[key] !== undefined) {
                shown[key] = processMeasure(given[key]);
            }
        }
        const { rowGroupBys } = model.metaData;
        const contextRows = given[rowsKey];
        const contextFirst = viewType === "pivot" && !loaded && contextRows;
        const rows = contextFirst || (groupBy.length ? groupBy : contextRows);
        if (rows && !(viewType === "pivot" && same(rows, rowGroupBys))) {
            shown[rowsKey] = viewType === "graph" ? specs(rows, fields) : rows;
        }
        return shown;
    }

    function write(shown) {
        const { globalContext, searchItems } = searchModel;
        // A default favorite replaces the defaults of the action in an address without settings.
        const replaced = Object.values(searchItems).some(
            (item) => item.type === "favorite" && item.isDefault
        );
        const allSettings = {};
        const changedSettings = {};
        for (const key of keys) {
            const isUnused =
                viewType === "graph" &&
                ((shown.graph_mode === "pie" && ["graph_order", "graph_stacked"].includes(key)) ||
                    (shown.graph_mode !== "line" && key === "graph_cumulated"));
            const plain = key in globalContext ? processMeasure(globalContext[key]) : linkDefaults[key];
            if (!isUnused) {
                allSettings[key] = shown[key];
                if (!same(shown[key], plain)) {
                    changedSettings[key] = shown[key];
                }
            }
        }
        const rows = shown[rowsKey];
        if (rows.length) {
            delete allSettings[rowsKey];
            delete changedSettings[rowsKey];
        }
        const viewSettings = replaced ? allSettings : changedSettings;
        const isPlain = !searchModel.groupBy.length && !replaced && same(rows, plainRows());
        searchModel.reportURLState = {
            groupBy: rows.length && !isPlain ? JSON.stringify(rows) : undefined,
            viewContext: Object.keys(viewSettings).length ? JSON.stringify(viewSettings) : undefined,
        };
        const isPlainAddress = Object.values(searchModel.getURLState()).every((value) => !value);
        if (isPlainAddress && isWithoutDefaultFilters(searchModel)) {
            searchModel.reportURLState.viewContext = JSON.stringify(allSettings);
        }
        controller.props.updateActionState(searchModel.getURLState());
    }

    function plainRows() {
        const rows = searchModel.globalContext[rowsKey] || linkDefaults[rowsKey];
        return viewType === "graph" ? specs(rows, fields) : rows;
    }

    const update = () => {
        if (!loaded || loading !== loaded) {
            write(expected()); // the view still shows the previous search
        } else {
            write(READ[viewType](model.metaData));
        }
    };
    onMounted(update);
    onPatched(update);
    useBus(searchModel, "update", () => write(expected()));
}

patch(GraphController.prototype, {
    setup() {
        super.setup(...arguments);
        useReportLink("graph", this);
    },
});

patch(PivotController.prototype, {
    setup() {
        super.setup(...arguments);
        useReportLink("pivot", this);
    },
});
