import { expect, test } from "@odoo/hoot";
import { queryAllTexts, queryOne } from "@odoo/hoot-dom";
import { mockDate, mockTimeZone } from "@odoo/hoot-mock";
import { defineMailModels } from "@mail/../tests/mail_test_helpers";
import { defineModels, fields, models, mountView, serverState } from "@web/../tests/web_test_helpers";
import "../src/task_remaining_days";

// Invented records only. "Today" is mocked, so each deadline is an offset
// from it: 8 October crosses into November, 10 December crosses into January.
class DeadlineTask extends models.Model {
    _name = "deadline.task";
    name = fields.Char();
    date_deadline = fields.Date();
}

// The task deadline is a date and time; days are counted in the user's zone.
class DeadlineMoment extends models.Model {
    _name = "deadline.moment";
    name = fields.Char();
    date_deadline = fields.Datetime();
}

defineMailModels();
defineModels([DeadlineTask, DeadlineMoment]);

function setDeadlines(deadlines, Model = DeadlineTask) {
    Model._records = deadlines.map((date, index) => ({
        id: index + 1, name: `Synthetic task ${index + 1}`, date_deadline: date,
    }));
}

function kanbanArch(widget) {
    return `<kanban><templates><t t-name="card">
        <field name="name"/>
        <field name="date_deadline" widget="${widget}"/>
    </t></templates></kanban>`;
}

async function mountKanban(widget = "usl_task_remaining_days", resModel = "deadline.task") {
    await mountView({ type: "kanban", resModel, arch: kanbanArch(widget) });
}

function deadlineTexts() {
    return queryAllTexts(".o_kanban_record .o_field_widget[name='date_deadline']");
}

function deadlineDiv(index) {
    return queryOne(`.o_kanban_record:eq(${index}) .o_field_widget[name='date_deadline'] > div`);
}

test("deadlines 31 to 45 days ahead read in days across a month change", async () => {
    mockDate("2017-10-08 15:35:11");
    setDeadlines([
        "2017-11-07", // +30
        "2017-11-08", // +31
        "2017-11-17", // +40
        "2017-11-22", // +45
        "2017-11-23", // +46
        "2017-12-07", // +60
    ]);
    await mountKanban();
    expect(deadlineTexts()).toEqual([
        "In 30 days",
        "In 31 days",
        "In 40 days",
        "In 45 days",
        "Next month",
        "In 2 months",
    ]);
});

test("deadlines 31 to 45 days ahead read in days across a year change", async () => {
    mockDate("2017-12-10 15:35:11");
    setDeadlines([
        "2018-01-19", // +40
        "2018-01-24", // +45
        "2018-01-25", // +46
        "2018-02-08", // +60
    ]);
    await mountKanban();
    expect(deadlineTexts()).toEqual(["In 40 days", "In 45 days", "Next year", "Next year"]);
});

test("today, past deadlines and empty deadlines keep the native text and colours", async () => {
    mockDate("2017-10-08 15:35:11");
    setDeadlines([
        "2017-10-08", // today
        "2017-10-07", // yesterday
        "2017-08-29", // -40
        false,
        "2017-11-17", // +40
    ]);
    await mountKanban();
    expect(deadlineTexts()).toEqual(["Today", "Yesterday", "2 months ago", "", "In 40 days"]);
    expect(deadlineDiv(0)).toHaveClass(["fw-bold", "text-warning"]);
    expect(deadlineDiv(1)).toHaveClass(["fw-bold", "text-danger"]);
    expect(deadlineDiv(2)).toHaveClass(["fw-bold", "text-danger"]);
    // A list would pass as soon as one class is missing: check each one.
    for (const className of ["fw-bold", "text-warning", "text-danger"]) {
        expect(deadlineDiv(4)).not.toHaveClass(className);
    }
});

test("a date-time deadline turns from 45 to 46 days at local midnight", async () => {
    mockTimeZone(2);
    mockDate("2017-10-08 15:35:11");
    setDeadlines([
        "2017-11-21 22:10:00", // 22 Nov 00:10 local: +45
        "2017-11-22 21:50:00", // 22 Nov 23:50 local: +45
        "2017-11-22 22:10:00", // 23 Nov 00:10 local: +46
    ], DeadlineMoment);
    await mountKanban("usl_task_remaining_days", "deadline.moment");
    expect(deadlineTexts()).toEqual(["In 45 days", "In 45 days", "Next month"]);
});

test("the exact date stays in the tooltip and the native field class stays", async () => {
    mockDate("2017-10-08 15:35:11");
    setDeadlines(["2017-11-17"]); // +40
    await mountKanban();
    expect(".o_kanban_record .o_field_widget[name='date_deadline']").toHaveClass(
        "o_field_remaining_days"
    );
    expect(deadlineDiv(0)).toHaveAttribute("title", "11/17/2017");
});

test("the new text follows the user's language", async () => {
    serverState.lang = "fr";
    mockDate("2017-12-10 15:35:11");
    setDeadlines(["2018-01-19", "2018-01-25"]); // +40, +46
    await mountKanban();
    expect(deadlineTexts()).toEqual(["Dans 40 jours", "L’année prochaine"]);
});

test("the native remaining_days widget is unchanged at 40 days", async () => {
    mockDate("2017-10-08 15:35:11");
    setDeadlines(["2017-11-17", "2017-11-22"]); // +40, +45
    await mountKanban("remaining_days");
    expect(deadlineTexts()).toEqual(["Next month", "Next month"]);
});
