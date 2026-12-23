// What an empty canvas can start from. Everything is an ordinary zone, text or arrow.
import { LOOK, ZONE, newId } from "./model.js";

const zone = (label, x, y, width, height, more) => ({ id: newId(), type: "group", label, x, y, width, height, ...more });
const text = (words, x, y, width, size = 24) => ({ id: newId(), type: "text", text: words, x, y, width, height: Math.round(size * 1.7), [LOOK]: { shape: "text", size } });
const columns = (labels, width, height, more = () => ({})) => labels.map((label, index) => zone(label, index * (width + 40), 0, width, height, more(index)));

/** [name, what it adds]. */
export function starts(t, links) {
    const milestones = links.filter(({ field, reached }) => field === "milestone_id" && !reached);
    const linked = (name, kept) => kept.length > 0 && [name, () => ({
        nodes: columns(kept.map((link) => link.name), 340, 700, (index) => ({ [ZONE]: { model: "project.task", field: kept[index].field, value: kept[index].value } })),
    })];
    return [
        linked("Project stages", links.filter(({ field }) => field === "stage_id")),
        linked("Project milestones", milestones.some(({ value }) => value) ? milestones : []),
        ["Brainstorm", () => ({
            nodes: [text(t("What are we looking for?"), 0, -110, 900, 40), ...columns([t("Ideas"), t("The best ones"), t("To do")], 700, 600, (index) => index && { width: 420, x: 740 + (index - 1) * 460 })],
        })],
        ["Impact and effort", () => {
            const [low, high] = [text(t("Little effort"), 0, 990, 300), text(t("A lot of effort"), 660, 990, 300)];
            const [strong, weak] = [text(t("High impact"), -260, 0, 220), text(t("Low impact"), -260, 920, 220)];
            const arrow = (from, fromSide, to, toSide) => ({ id: newId(), fromNode: from.id, fromSide, toNode: to.id, toSide });
            return {
                nodes: [
                    zone(t("Do first"), 0, 0, 460, 440, { color: "4" }), zone(t("Plan"), 500, 0, 460, 440, { color: "5" }),
                    zone(t("If there is time"), 0, 520, 460, 440, { color: "3" }), zone(t("Leave out"), 500, 520, 460, 440, { color: "1" }),
                    low, high, strong, weak,
                ],
                edges: [arrow(low, "right", high, "left"), arrow(weak, "top", strong, "bottom")],
            };
        }],
        ["Retrospective", () => ({ nodes: columns([t("What went well"), t("What to improve"), t("What we will do")], 460, 640, (index) => ({ color: ["4", "2", "5"][index] })) })],
    ].filter(Boolean);
}
