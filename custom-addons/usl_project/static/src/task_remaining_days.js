import { registry } from "@web/core/registry";
import { capitalize } from "@web/core/utils/strings";
import {
    RemainingDaysField,
    remainingDaysField,
} from "@web/views/fields/remaining_days/remaining_days_field";

// The native field counts in days up to 30 days, then says "Next month" or
// "Next year". On task cards, a deadline up to 45 days ahead keeps counting in
// days. Every other case, colours and the tooltip stay native.
export class TaskRemainingDaysField extends RemainingDaysField {
    get diffString() {
        const diffDays = this.diffDays;
        if (diffDays !== null && diffDays > 30 && diffDays <= 45) {
            const { record, name } = this.props;
            return capitalize(record.data[name].toRelativeCalendar({ unit: "days" }));
        }
        return super.diffString;
    }
}

registry.category("fields").add("usl_task_remaining_days", {
    ...remainingDaysField,
    component: TaskRemainingDaysField,
    additionalClasses: ["o_field_remaining_days"],
});
