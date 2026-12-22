import { expect, test } from "@odoo/hoot";
import { ExpenseKanbanController } from "@hr_expense/views/kanban";
import { ExpenseListController } from "@hr_expense/views/list";

import {
    batchActionIsPrimary,
    canCreateExpenseBatch,
    refreshExpenseList,
} from "../src/js/expense_batch_list";
import { attentionIconClass } from "../src/js/expense_batch_attention_field";
import {
    expenseProgressSegments,
    parseExpenseProgressBreakdown,
} from "../src/js/expense_batch_progress_field";
import {
    EXPENSE_BATCH_ADD_STATES,
    expenseBatchCandidateDomain,
    relationalId,
} from "../src/js/expense_batch_form";
import {
    activeQuickFilterName,
    quickFilterItemIds,
} from "../src/js/expense_batch_workspace";

function record(state, expenseBatchId = false) {
    return {
        data: {
            state,
            expense_batch_id: expenseBatchId,
        },
    };
}

test("batch-oriented selection hides Submit while standalone native submission stays available", () => {
    for (const Controller of [ExpenseListController, ExpenseKanbanController]) {
        const show = (context, records, action = "action_submit") =>
            Boolean(
                Controller.prototype._displayAction.call(
                    {
                        props: { context },
                        model: { root: { selection: records } },
                        userIsExpenseTeamApprover: true,
                    },
                    action
                )
            );
        expect(show({ usl_expense_batch_flow: true }, [record("draft")])).toBe(false);
        expect(show({}, [record("draft", [11, "[QA] Batch"])])).toBe(false);
        expect(show({}, [record("draft"), record("draft", [11, "[QA] Batch"])])).toBe(false);
        expect(show({}, [record("draft")])).toBe(true);
        expect(show({}, [record("approved")])).toBe(false);
        // Only Submit is withheld: a batched expense can still be approved.
        expect(show({}, [record("submitted", [11, "[QA] Batch"])], "action_approve")).toBe(true);
    }
});

test("batch creation accepts only unbatched eligible expense states", () => {
    expect(canCreateExpenseBatch([])).toBe(false);
    expect(canCreateExpenseBatch([record("draft")])).toBe(true);
    expect(canCreateExpenseBatch([record("approved")])).toBe(true);
    expect(canCreateExpenseBatch([record("posted")])).toBe(true);
    expect(
        canCreateExpenseBatch([
            record("draft"),
            record("approved"),
            record("posted"),
        ])
    ).toBe(true);

    for (const state of ["submitted", "in_payment", "paid", "refused"]) {
        expect(canCreateExpenseBatch([record(state)])).toBe(false);
    }
    expect(canCreateExpenseBatch([record("draft", [42, "Existing batch"])])).toBe(
        false
    );
});

test("batch assignment is the primary action for every eligible selection", () => {
    expect(batchActionIsPrimary([record("draft")])).toBe(true);
    expect(batchActionIsPrimary([record("draft"), record("draft")])).toBe(true);
    expect(batchActionIsPrimary([record("draft"), record("submitted")])).toBe(
        false
    );
});

test("closing the batch wizard reloads and renders the expense list", async () => {
    const controller = {
        model: {
            root: {
                async load() {
                    expect.step("load");
                },
            },
        },
        render(force) {
            expect.step(`render:${force}`);
        },
    };

    await refreshExpenseList(controller);

    expect.verifySteps(["load", "render:true"]);
});

test("attention indicator stays compact and distinguishes warnings from locks", () => {
    expect(attentionIconClass("warning")).toInclude("text-warning");
    expect(attentionIconClass("info")).toInclude("fa-lock");
});

test("a settled line shows its advisory note as information, not as a lock", () => {
    expect(attentionIconClass("info", { advisory: true })).toInclude("fa-info-circle");
    expect(attentionIconClass("info", { advisory: true })).not.toInclude("text-warning");
    expect(attentionIconClass("warning", { advisory: true })).toInclude("text-warning");
});

test("expense progress keeps every state as a proportional segment", () => {
    expect(
        expenseProgressSegments(
            '{"draft":2,"submitted":1,"approved":3,"posted":4,' +
                '"in_payment":5,"paid":6,"refused":1}',
        ).map(({ key, count }) => [key, count]),
    ).toEqual([
        ["draft", 2],
        ["submitted", 1],
        ["approved", 3],
        ["posted", 4],
        ["in_payment", 5],
        ["paid", 6],
        ["refused", 1],
    ]);
});

test("expense progress safely ignores malformed presentation data", () => {
    expect(parseExpenseProgressBreakdown("not-json")).toEqual({});
    expect(parseExpenseProgressBreakdown("[]")).toEqual({});
    expect(expenseProgressSegments('{"draft":-1,"paid":"invalid"}')).toEqual(
        [],
    );
});

test("direct Batch picker keeps the server eligibility and ownership domain", () => {
    expect(relationalId([7, "Valentin"])).toBe(7);
    expect(relationalId({ id: 8, display_name: "USL" })).toBe(8);
    expect(EXPENSE_BATCH_ADD_STATES).toEqual(["draft", "approved", "posted"]);
    expect(
        expenseBatchCandidateDomain({
            employee_id: [7, "Valentin"],
            company_id: { id: 8, display_name: "USL" },
        }),
    ).toEqual([
        ["employee_id", "=", 7],
        ["company_id", "=", 8],
        ["expense_batch_id", "=", false],
        ["state", "in", ["draft", "approved", "posted"]],
    ]);
});

test("batch quick filters expose one clear active workspace", () => {
    const searchItems = {
        1: { id: 1, name: "open_batches" },
        2: { id: 2, name: "needs_information" },
        3: { id: 3, name: "my_batches" },
        4: { id: 4, name: "exceptions" },
        5: { id: 5, name: "unrelated" },
    };

    expect(activeQuickFilterName(searchItems, [])).toBe("all");
    expect(activeQuickFilterName(searchItems, [{ searchItemId: 2 }])).toBe(
        "needs_information",
    );
    expect(quickFilterItemIds(searchItems)).toEqual([1, 2, 3, 4]);
});
