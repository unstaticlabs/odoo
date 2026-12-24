/** The part of a canvas to draw: the screen and one more on each side. The same part while it holds the screen and is not much too large. */
export const areaOf = ({ transform: [left, top, zoom], width: wide, height: high }, last) => {
    const [x, y, width, height] = [-left / zoom, -top / zoom, wide / zoom, high / zoom];
    const holds = last && x >= last.x && y >= last.y && x + width <= last.x + last.width && y + height <= last.y + last.height;
    return holds && last.width <= width * 8 ? last : { x: x - width, y: y - height, width: width * 3, height: height * 3 };
};

export const meets = ({ position: { x, y }, width, height }, area) => x < area.x + area.width && x + width > area.x && y < area.y + area.height && y + height > area.y;
