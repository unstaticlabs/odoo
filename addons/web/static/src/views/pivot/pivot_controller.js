import { useLayoutEffect, useRef } from "@web/owl2/utils";
import { Layout } from "@web/search/layout";
import { useModelWithSampleData } from "@web/model/model";
import { standardViewProps } from "@web/views/standard_view_props";
import { useSetupAction } from "@web/search/action_hook";
import { SearchBar } from "@web/search/search_bar/search_bar";
import { useSearchBarToggler } from "@web/search/search_bar/search_bar_toggler";
import { CogMenu } from "@web/search/cog_menu/cog_menu";
import { Widget } from "@web/views/widgets/widget";
import { ActionHelper } from "@web/views/action_helper";
import { useBus } from "@web/core/utils/hooks";

import { Component, onMounted, onPatched } from "@odoo/owl";

export class PivotController extends Component {
    static template = "web.PivotView";
    static components = { Layout, SearchBar, CogMenu, Widget, ActionHelper };
    static props = {
        ...standardViewProps,
        Model: Function,
        modelParams: Object,
        Renderer: Function,
        buttonTemplate: String,
    };

    setup() {
        this.model = useModelWithSampleData(
            this.props.Model,
            this.props.modelParams,
            this.modelOptions
        );
        // The grouping of a URL is what was on screen: it wins over the default rows of the action.
        this.model.reload = Boolean(this.props.urlState?.groupBy);
        onMounted(() => this.updateURLState());
        onPatched(() => this.updateURLState());
        useBus(this.env.searchModel, "update", () => this.updateURLState({ searchChanged: true }));

        const { setScrollFromState } = useSetupAction({
            rootRef: useRef("root"),
            getLocalState: () => {
                const { data, metaData } = this.model;
                return { data, metaData };
            },
            getContext: () => this.getContext(),
        });
        useLayoutEffect(
            (isReady) => {
                if (isReady) {
                    setScrollFromState();
                }
            },
            () => [this.model.isReady]
        );
        this.searchBarToggler = useSearchBarToggler();
    }

    /**
     * The headers of the table regroup it without the search: give what they show to the URL.
     * A search that changed has its own grouping, or keeps the one of the table.
     */
    updateURLState({ searchChanged = false } = {}) {
        const { searchModel } = this.env;
        const { metaData, searchParams, shownSearchParams } = this.model;
        if (!this.model.isReady || (!searchChanged && searchParams !== shownSearchParams)) {
            return; // the table still shows the previous search
        }
        const { context, groupBy } = searchModel;
        const rows = groupBy.length ? groupBy : context.pivot_row_groupby;
        const columns = context.pivot_column_groupby;
        const isNew = (groupBys, loaded) =>
            searchChanged && groupBys && JSON.stringify(groupBys) !== JSON.stringify(loaded);
        const shown = [
            isNew(rows, metaData.rowGroupBys) ? rows : metaData.fullRowGroupBys,
            isNew(columns, metaData.colGroupBys) ? columns : metaData.fullColGroupBys,
        ];
        const fromSearch = [rows || metaData.archRowGroupBys, columns || metaData.archColGroupBys];
        searchModel.shownViewContext =
            JSON.stringify(shown) === JSON.stringify(fromSearch)
                ? undefined
                : { pivot_row_groupby: shown[0], pivot_column_groupby: shown[1] };
        this.props.updateActionState?.(searchModel.getURLState());
    }

    get displayNoContent() {
        if (this.props.info.noContentHelp === false) {
            return false;
        }
        const { metaData, useSampleModel } = this.model;
        return useSampleModel || !this.model.hasData() || !metaData.activeMeasures.length;
    }

    get modelOptions() {
        return {
            lazy:
                !this.env.config.isReloadingController &&
                !this.env.inDialog &&
                !!this.props.display.controlPanel,
        };
    }

    /**
     * @returns {Object}
     */
    getContext() {
        return {
            pivot_measures: this.model.metaData.activeMeasures,
            pivot_column_groupby: this.model.metaData.fullColGroupBys,
            pivot_row_groupby: this.model.metaData.fullRowGroupBys,
        };
    }
}
