import { Component, onWillStart } from "@odoo/owl";
import { _t } from "@web/core/l10n/translation";
import { user } from "@web/core/user";
import { useService } from "@web/core/utils/hooks";
import { FormViewDialog } from "@web/views/view_dialogs/form_view_dialog";

import { FILES } from "../file/live_files";

/** The buttons that start a note or a canvas, in every view. */
export class NewFile extends Component {
    static template = "usl_knowledge.NewFile";
    static props = {
        // The project of what is on the screen, if there is one.
        project: Function,
        open: Function,
    };

    setup() {
        this.orm = useService("orm");
        this.dialog = useService("dialog");
        onWillStart(async () => {
            this.canCreate = await user.checkAccessRight(FILES, "create");
        });
    }

    async create(kind) {
        const project = this.props.project();
        if (kind === "note" && project) {
            // Named on its page, as in Obsidian.
            const [id] = await this.orm.create(FILES, [{ name: "", kind, project_id: project }]);
            return this.props.open({ id, kind }, { isNew: true });
        }
        this.dialog.add(FormViewDialog, {
            resModel: FILES,
            title: kind === "note" ? _t("New note") : _t("New canvas"),
            context: { default_kind: kind, default_project_id: project || false },
            canExpand: false,
            onRecordSaved: ({ resId: id }) => this.props.open({ id, kind }, { isMade: true }),
        });
    }
}
