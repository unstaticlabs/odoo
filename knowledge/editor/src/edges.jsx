import { BaseEdge, EdgeLabelRenderer, getBezierPath, getSmoothStepPath, getStraightPath } from "@xyflow/react";
import { useState } from "react";

import { LOOK, headHalf } from "./model.js";
import { useZoom } from "./nodes.jsx";

export function CanvasEdge({ id, sourceX: x1, sourceY: y1, targetX: x2, targetY: y2, sourcePosition, targetPosition, markerStart, markerEnd, style, data, selected }) {
    const { path: way, offset, dashed } = data.edge[LOOK] || {};
    const [[dx1, dy1], [dx2, dy2]] = data.touches;
    const [sourceX, sourceY, targetX, targetY] = [x1 + dx1, y1 + dy1, x2 + dx2, y2 + dy2];
    const route = { straight: getStraightPath, elbow: getSmoothStepPath }[way] || getBezierPath;
    const [path, middleX, middleY] = route({ sourceX, sourceY, sourcePosition, targetX, targetY, targetPosition, ...(way === "elbow" && { borderRadius: 24, offset: offset > 0 ? offset : 20 }) });
    const drawn = { ...style, strokeDasharray: dashed ? "16 10" : undefined };
    // Two arrows drawn over each other, one each way: each is picked near its head.
    const [half, x, y] = data.shared && route === getBezierPath ? headHalf(path, markerStart && !markerEnd) : [null, middleX, middleY];
    const { live, canWrite, t } = data.context;
    const [editing, setEditing] = useState(false);
    const label = data.edge.label;
    // Readable from further away, up to a point: a label must not hide its arrow.
    const zoom = useZoom((zoom) => Math.min(1.5, Math.max(1, 1 / zoom)));
    return (
        <>
            <BaseEdge id={id} path={path} markerStart={markerStart} markerEnd={markerEnd} style={half ? { ...drawn, pointerEvents: "none" } : drawn} interactionWidth={half ? 0 : 20} />
            {half && <path className="react-flow__edge-interaction" d={half} fill="none" strokeOpacity={0} strokeWidth={20} />}
            {(label || selected) && (
                <EdgeLabelRenderer>
                    <div
                        data-edge={id}
                        className={`uk-edge-label nodrag nopan ${label ? "" : "is-empty"}`}
                        style={{ transform: `translate(-50%, -50%) translate(${x}px, ${y}px) scale(${zoom})` }}
                        onDoubleClick={() => canWrite && setEditing(true)}
                    >
                        {editing ? (
                            <input
                                autoFocus
                                defaultValue={label || ""}
                                onKeyDown={(event) => {
                                    event.stopPropagation();
                                    event.key === "Enter" && event.target.blur();
                                }}
                                onChange={(event) => live.patch(live.edges, id, { label: event.target.value || undefined })}
                                onBlur={() => setEditing(false)}
                            />
                        ) : (
                            label || (canWrite && t("Label"))
                        )}
                    </div>
                </EdgeLabelRenderer>
            )}
        </>
    );
}
