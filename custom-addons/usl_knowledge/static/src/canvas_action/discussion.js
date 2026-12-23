import { useChildSubEnv, useRef } from "@web/owl2/utils";
import { Component } from "@odoo/owl";
import { isEventHandled } from "@web/core/utils/misc";
import { Composer } from "@mail/core/common/composer";
import { Thread } from "@mail/core/common/thread";
import { useMessageScrolling } from "@mail/utils/common/hooks";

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
