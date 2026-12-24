import { Domain } from "@web/core/domain";
import { RelationalModel } from "@web/model/relational_model/relational_model";

import { FILES } from "../file/live_files";

export const isSearch = (domain) => domain.some((one) => one[0] === "search_text");

/** What a search finds by its words shows at once. What is near by subject takes longer, and comes after. */
export class FilesModel extends RelationalModel {
    async load(params = {}) {
        const turn = (this.turn = (this.turn || 0) + 1);
        await super.load(params);
        const { domain, context, groupBy = [] } = params;
        if (!domain || !isSearch(domain) || groupBy.length) {
            return;
        }
        this.orm.silent.call(FILES, "search_related", [domain], { context }).then(async (related) => {
            if (related?.length && turn === this.turn) {
                const near = [["id", "in", related.map(([id]) => id)]];
                await super.load({ ...params, domain: Domain.or([domain, near]).toList(), context: { ...context, usl_knowledge_related: JSON.stringify(related) } });
                this.notify();
            }
        }, () => {});
    }
}
