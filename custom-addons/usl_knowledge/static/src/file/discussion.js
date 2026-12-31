import { useChildSubEnv, useEnv, useRef, useState } from "@web/owl2/utils";
import { Component } from "@odoo/owl";
import { isHtmlEmpty } from "@web/core/utils/html";
import { isEventHandled } from "@web/core/utils/misc";
import { Composer } from "@mail/core/common/composer";
import { Thread } from "@mail/core/common/thread";
import { useMessageScrolling } from "@mail/utils/common/hooks";

export const COMMENT = "usl.knowledge.comment";

/** Text or files that Odoo does not have yet; while a message is on its way, they are still there. */
const unsent = ({ composer }) => !isHtmlEmpty(composer.composerHtml) || composer.attachments.length > 0;

/** The one discussion on the screen: `show` settles once the person left it. */
export function useDiscussion() {
    const { services } = useEnv();
    const state = useState({ shown: null });
    let left;
    const show = ({ model, id, name, done, isNew }) => {
        const key = `${model},${id}`;
        if (state.shown?.key === key) {
            return left;
        }
        state.shown?.props.close();
        const thread = services["mail.store"]["mail.thread"].insert({ model, id });
        left = new Promise((settle) => {
            const close = () => {
                state.shown = null;
                // Only a comment made just now goes away when it says nothing: the text of
                // another one may wait on the device where it was written.
                const empty = isNew && !unsent(thread);
                // Offline it stays, and only its author sees it.
                settle(empty && services.orm.silent.call(COMMENT, "discard", [[id]]).catch(() => {}));
            };
            const resolve = () => services.orm.call(COMMENT, "write", [[id], { done: !done }]).then(close);
            state.shown = { key, props: { thread, name, done, close, ...(model === COMMENT && { resolve }) } };
        });
        return left;
    };
    return { state, show };
}

/** The discussion of a comment or of a record, next to the canvas. */
export class Discussion extends Component {
    static template = "usl_knowledge.Discussion";
    static components = { Composer, Thread };
    static props = { thread: Object, name: String, resolve: { type: Function, optional: true }, done: { type: Boolean, optional: true }, close: Function };

    setup() {
        this.thread = this.props.thread;
        this.scroll = useRef("scroll");
        // A note stays between colleagues. On a comment, everyone who wrote there is told.
        this.type = this.props.resolve ? "message" : "note";
        useChildSubEnv({ inChatter: { aside: true }, messageHighlight: useMessageScrolling({ thread: () => this.thread }) });
    }

    onKeydown(ev) {
        // The first Escape closes the list of people, as in Odoo's own chat.
        if (ev.key === "Escape" && !isEventHandled(ev, "NavigableList.close")) {
            this.props.close();
        }
    }
}
