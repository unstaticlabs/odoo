import { defineMailModels } from "@mail/../tests/mail_test_helpers";
import { beforeEach, expect, test } from "@odoo/hoot";
import { mountWithCleanup, onRpc, patchWithCleanup } from "@web/../tests/web_test_helpers";

import { MAP, PlanSheet } from "@usl_knowledge/canvas_view/plan_sheet";

defineMailModels();

const FILES = "usl.knowledge.canvas";
const plan = (values) => ({
    canvas: 9, live: true, project: "Kiln", user: { id: 1, name: "Ada", color: "#123456" }, write: true, stages: [], milestones: [],
    boards: [{ id: 1, name: "Bricks", path: "Kiln/Bricks.canvas" }, { id: 2, name: "Heat", path: "Kiln/Heat.canvas" }],
    ...values,
});
let host;

beforeEach(() => {
    patchWithCleanup(globalThis, {
        USLCanvasEditor: {
            choices: () => ({}),
            mountPlan(element, given) {
                host = given;
                const live = { host, refused: false, getState: () => ({ saved: true, link: "live" }), setExpired() {} };
                return { live, refresh: () => expect.step("refresh"), unmount() {} };
            },
        },
    });
});

const open = (values) => {
    const handle = {};
    return mountWithCleanup(PlanSheet, { props: { projectId: 5, plan: plan(values), openFile() {}, up() {}, tasks: { load() {}, groupBy: () => "stage_id" }, handle } }).then(() => handle);
};

test("the canvases of a plan ask for their rooms in one request", async () => {
    onRpc(FILES, "open_sessions", ({ args: [ids] }) => {
        expect.step(ids);
        return ids.map((id) => (id === 2 ? { id, denied: true } : { id, url: `ws://${id}`, http: `http://${id}`, token: `for ${id}`, name: "x", place: "" }));
    });
    await open();
    // Before they ask: each of them would wait for its turn.
    expect.verifySteps([[9, 1, 2]]);
    const [own, bricks, heat] = await Promise.all([host.openSession(), host.boardHost(1).openSession(), host.boardHost(2).openSession().catch((error) => error)]);
    expect(own).toEqual({ url: "ws://9", http: "http://9", token: "for 9" });
    expect(bricks.token).toBe("for 1");
    // Only the canvas that was closed to this person stays away.
    expect(heat.denied).toBe(true);
    expect.verifySteps([]);

    // A pass serves once. Those that need another one ask together.
    await Promise.all([host.openSession(), host.boardHost(1).openSession()]);
    expect.verifySteps([[9, 1]]);
});

test("each canvas of a plan gets its own comments and changes", async () => {
    onRpc(FILES, "*", ({ method, args }) => method !== "open_sessions" && !expect.step([method, ...args]));
    onRpc(MAP, "*", ({ method, args }) => !expect.step([method, ...args]));
    await open();
    await host.addComment({ canvas: 2, name: "Too hot", card: "a", x: 1, y: 2 });
    await host.moveComments(1, 2, { a: "b" });
    await host.renameBoard(2, "Heat of the kiln");
    await host.setField({ canvas: 1, model: "project.task", id: 7, field: "stage_id", value: 3 });
    await host.readCards([{ model: "project.task", id: 7 }], { 1: [7] });

    expect.verifySteps([
        ["add_comment", [2], "Too hot", "a", 1, 2],
        ["move_comments", [1], 2, { a: "b" }],
        ["write", [2], { name: "Heat of the kiln" }],
        ["set_field", [1], "project.task", 7, "stage_id", 3],
        ["read_cards", 5, [{ model: "project.task", id: 7 }], { 1: [7] }],
    ]);
});

test("a reader without a plan writes nothing", async () => {
    onRpc(FILES, "open_sessions", () => []);
    onRpc(FILES, "resolve", ({ args }) => {
        expect.step(args);
        return [];
    });
    const handle = await open({ canvas: false, write: false });

    expect(host.plan).toBe(null);
    expect(host.createBoard).toBe(null);
    await host.openNote("Bricks", { preventDefault() {} });
    // Any canvas of the project knows its notes.
    expect.verifySteps([[[1], ["Bricks"]]]);
    handle.refresh();
    expect.verifySteps(["refresh"]);
});
