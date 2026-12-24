/** The part of a canvas to draw: the screen and one more on each side. The same part while it holds the screen and is not much too large. */
export const areaOf = ({ transform: [left, top, zoom], width: wide, height: high }, last) => {
    const [x, y, width, height] = [-left / zoom, -top / zoom, wide / zoom, high / zoom];
    const holds = last && x >= last.x && y >= last.y && x + width <= last.x + last.width && y + height <= last.y + last.height;
    return holds && last.width <= width * 8 ? last : { x: x - width, y: y - height, width: width * 3, height: height * 3 };
};

export const meets = ({ position: { x, y }, width, height }, area) => x < area.x + area.width && x + width > area.x && y < area.y + area.height && y + height > area.y;

/** A smaller board draws all its cards, and Tab goes from one to the next anywhere on it. */
export const MANY = 150;

/** The cards too far to draw. Never the one somebody writes in: a card that is not drawn takes no letter. */
export const awayFrom = (items, area, writing) => new Set(items.length > MANY ? items.filter((item) => item.id !== writing && !meets(item, area)).map(({ id }) => id) : []);
