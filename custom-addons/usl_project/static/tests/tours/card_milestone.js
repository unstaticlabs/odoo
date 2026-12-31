import { registry } from "@web/core/registry";

registry.category("web_tour.tours").add("usl_card_milestone", {
    steps: () => [
        { trigger: ".o_form_view .nav-link[name='usl_milestone']", run: "click" },
        { trigger: "button[name='action_usl_create_milestone']", run: "click" },
        { trigger: ".modal .o_field_widget[name='project_id'] input", run: "edit [QA Card] Delivery" },
        { trigger: ".o-autocomplete--dropdown-item:contains('[QA Card] Delivery')", run: "click" },
        { trigger: ".modal button[name='action_create']:contains('Create milestone')", run: "click" },
        { trigger: "body:not(.modal-open) .o_field_widget[name='usl_milestone_id']:contains('[QA Card] Open the shop')" },
        { trigger: ".o_field_widget[name='usl_milestone_task_ids'] .o_field_x2many_list_row_add button", run: "click" },
        { trigger: ".modal .o_create_button", run: "click" },
        { trigger: ".modal .o_form_view .o_field_widget[name='name'] textarea", run: "edit [QA Card] Order the shelves" },
        { trigger: ".modal .o_form_button_save", run: "click" },
        { trigger: "body:not(.modal-open) .o_field_widget[name='usl_milestone_task_ids'] .o_data_row:contains('Order the shelves')" },
        { trigger: ".o_form_button_save", run: "click" },
        { trigger: ".o_form_view:has(.o_form_status_indicator_buttons.invisible)" },
        { trigger: "button[name='action_usl_unlink_milestone']", run: "click" },
        { trigger: "button[name='action_usl_create_milestone']" },
    ],
});
