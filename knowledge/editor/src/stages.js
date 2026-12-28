// Zones linked to a stage or a milestone: a card dropped in one changes its task in Odoo.
import { useCallback, useEffect, useMemo, useState } from "react";

import { LINKS, RECORD, ZONE, homeOf, isRecord, linkedTo, recordKey, valueOf } from "./model.js";
import { linkedZones, zoneMoves } from "./moves.js";

/** `held` is what a person is dragging now, `known` what useRecords() gives. */
export function useStages(live, host, t, fail, { nodes, ready }, { records, keep, nextTurn }, held) {
    // What a zone can be linked to in this project: { field, value, name }.
    const [links, setLinks] = useState([]);
    useEffect(() => {
        const read = async () => {
            const [stages, milestones] = await Promise.all([host.readStages(), host.readMilestones()]);
            const link = (field) => ({ id, name, is_reached }) => ({ field, value: id, name, ...(is_reached && { reached: true }) });
            setLinks([
                ...stages.map(link("stage_id")),
                ...milestones.map(link("milestone_id")),
                ...(milestones.length ? [{ field: "milestone_id", value: false, name: t("No milestone") }] : []),
            ]);
        };
        read().catch(fail);
    }, [host]);
    const moves = useMemo(() => {
        const deps = { live, host, t, fail, keep, nextTurn };
        // A plan has several files, and cards that go from one to another.
        return live.moves ? live.moves(deps) : zoneMoves(deps);
    }, [live, host, keep, nextTurn]);
    useEffect(() => (ready ? moves.start() : undefined), [moves, ready]);
    const [mismatches, zoneCounts] = useMemo(() => {
        const wrong = {};
        const counts = {};
        for (const card of nodes.filter(isRecord)) {
            const record = records[recordKey(card[RECORD])];
            for (const zone of linkedZones(nodes, card)) {
                const { field, value } = zone[ZONE];
                counts[zone.id] = (counts[zone.id] || 0) + 1;
                // A task always has a stage in its project; it may have no milestone.
                const says = record && !record.hidden && (record[LINKS[field]] || (field === "milestone_id" && record.milestone === false));
                const known = links.some((link) => linkedTo(zone[ZONE], link));
                if (says && known && valueOf(record, field) !== value && !held.current && !moves.isMoving(card.id, field)) {
                    wrong[card.id] ??= { zone, home: homeOf(nodes, card, { field, value: valueOf(record, field) }) };
                }
            }
        }
        return [wrong, counts];
    }, [nodes, records, links, moves]);
    const settle = useCallback((places, start) => moves.settle(places, start, records), [moves, records]);
    return { links, mismatches, zoneCounts, applyZone: moves.apply, putAway: moves.putAway, choosing: moves.choosing, settle };
}
