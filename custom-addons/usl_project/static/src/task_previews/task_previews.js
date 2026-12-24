import { reactive, useState } from "@web/owl2/utils";
import { browser } from "@web/core/browser/browser";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import {
    AttachmentImageField,
    attachmentImageField,
} from "@web/views/fields/attachment_image/attachment_image_field";

const STORAGE_KEY = "usl_project.show_nsfw_previews";

/** One choice for this browser: NSFW previews stay blurred until it is made. */
export const taskPreviewsService = {
    start() {
        return reactive({
            shown: browser.localStorage.getItem(STORAGE_KEY) === "true",
            toggle() {
                this.shown = !this.shown;
                browser.localStorage.setItem(STORAGE_KEY, this.shown);
            },
        });
    },
};
registry.category("services").add("usl_task_previews", taskPreviewsService);

/** Whether a loaded card of this list, or of its groups, has a preview to blur. */
export function hasNsfwPreview(list) {
    return list.groups
        ? list.groups.some((group) => hasNsfwPreview(group.list))
        : list.records.some(({ data }) => data.usl_project_nsfw && data.displayed_image_id);
}

export class TaskPreviewField extends AttachmentImageField {
    static template = "usl_project.TaskPreviewField";

    setup() {
        super.setup();
        this.taskPreviews = useState(useService("usl_task_previews"));
    }

    get blurred() {
        return this.props.record.data.usl_project_nsfw && !this.taskPreviews.shown;
    }
}

// The view keeps "attachment_image": Odoo opens "Set Cover Image" for that widget only.
registry.category("fields").add("usl_task_swimlanes.attachment_image", {
    ...attachmentImageField,
    component: TaskPreviewField,
    fieldDependencies: [{ name: "usl_project_nsfw", type: "boolean" }],
});
