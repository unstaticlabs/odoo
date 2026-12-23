import { FormViewDialog } from "@web/views/view_dialogs/form_view_dialog";

/**
 * A record opened from a canvas.
 *
 * Escape and the cross save what was typed, as leaving the full form does. The
 * dialog stays open when Odoo refuses it. Only "Discard" drops it.
 */
export class RecordDialog extends FormViewDialog {
    setup() {
        super.setup();
        let leaving = null;
        let discarded = false;
        // The button of a form that has its own, such as an activity.
        this.viewProps.onDiscard = () => (discarded = true);
        const leave = async (params) => {
            const { callbacks } = this.viewProps.__beforeLeave__;
            const answers = await Promise.all(callbacks.map((callback) => callback()));
            answers.includes(false) || discarded || this.props.close(params);
        };
        // Written and never read here: a component that reads what it writes is drawn without end.
        this.env.dialogData.dismiss = undefined;
        this.env.dialogData.close = (params) =>
            // Also while a save is under way: nobody waits for it any more.
            discarded ? this.props.close(params) : (leaving ||= leave(params).finally(() => (leaving = null)));
    }
}
