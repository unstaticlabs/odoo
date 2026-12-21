import { ActivityMenu } from "@mail/core/web/activity_menu";
import { patch } from "@web/core/utils/patch";

/**
 * "View all activities" and "Show all activities" promise the user's whole list, but the
 * stock "My Activities" action opens it filtered to Overdue and Today. The action's own
 * context wins over `additionalContext`, so the context is replaced on the loaded action
 * (as the calendar popover already does), keeping only the "My Activities" facet and
 * `force_search_count`. The list stays ordered by due date, so late items stay on top.
 */
export const ALL_ACTIVITIES_CONTEXT = {
    force_search_count: 1,
    search_default_filter_activities_my: 1,
};

export async function openAllActivities(actionService, options = {}) {
    const action = await actionService.loadAction("mail.mail_activity_action_my");
    action.context = { ...ALL_ACTIVITIES_CONTEXT };
    return actionService.doAction(action, { ...options, clearBreadcrumbs: true });
}

patch(ActivityMenu.prototype, {
    openMyActivities(newWindow) {
        this.dropdown.close();
        return openAllActivities(this.action, { newWindow });
    },
});
