import { Component, markRaw, onMounted, onWillUnmount } from "@odoo/owl";
import { useExternalListener, useRef, useState } from "@web/owl2/utils";
import { _t } from "@web/core/l10n/translation";
import { registry } from "@web/core/registry";
import { user } from "@web/core/user";
import { useService } from "@web/core/utils/hooks";
import { VoiceCapture } from "./capture";
import { captionBox, captureTarget, caretRect, dictationTarget, typeHost, wantsMicrophone } from "./dictation_target";
import { requestDictation } from "./dictation_request";
import { VoiceMeter } from "./meter";
import {
    claimRecording, disownRecording, downloadRecording, forgetRecording, hasUnstoredRecordings, keepRecording, keptBus, keptRecordings, listenOtherTabs, newRecordingId,
    offerUndo, ownRecording, recordingTime,
    uniqueMessage,
} from "./recording_store";
import { uploadVoiceNote } from "./voice_note_upload";

/**
 * Odoo closes a quick-create field, a list row or a popover on any click it sees outside
 * it, and each component decides that in its own way. The controls act on the field that
 * keeps the focus, so their pointer events are handled here, first, and reach nobody else.
 * This module is loaded before any component is mounted, so these listeners run first.
 */
const ACTIONS = ["record", "stop", "cancel", "stopWaiting", "retry", "download", "discard", "copyText", "collapseStored", "expandStored"];
let mounted = null;
for (const type of ["pointerdown", "mousedown", "touchstart", "pointerup", "mouseup", "touchend", "click"]) {
    window.addEventListener(type, (ev) => {
        if (!mounted || !(ev.target instanceof Element) || !ev.target.closest(".o-usl-dictation")) {
            return;
        }
        ev.stopImmediatePropagation();
        if (type === "mousedown" && ev.target.closest(".o-usl-dictation-controls, .o-usl-stored button")) {
            ev.preventDefault(); // the field keeps the focus and its selection
        }
        const action = type === "click" && ev.target.closest("[data-usl-action]")?.dataset.uslAction;
        if (type === "click" && mounted.target?.isConnected &&
                document.activeElement?.closest(".o-usl-dictation-controls")) {
            mounted.target.focus(); // a touch moves the focus to the button: give it back
        }
        if (ACTIONS.includes(action)) {
            // An unused recording offered at the start of a page is named by its id.
            mounted[action](ev.target.closest("[data-usl-action]").dataset.uslId);
        }
    }, true);
}

export class FieldDictation extends Component {
    static template = "usl_voice.FieldDictation";
    static props = {};
    static components = { VoiceMeter };
    setup() {
        this.notify = useService("notification");
        mounted = this;
        this.root = useRef("controls");
        this.caption = useRef("caption");
        this.state = useState({ mode: "idle", visible: false, typing: false, above: true, inside: false, x: 0, y: 0, preview: "", caption: "", clipped: false, recovered: "",
            // Why the recording waits: the worker is busy ("busy") or heard nothing ("silent").
            reason: "busy", stored: [], collapsed: false });
        this.spares = [];
        this.refreshStored = () => this.loadStored();
        keptBus.addEventListener("change", this.refreshStored);
        this.stopListening = listenOtherTabs(this.refreshStored);
        useExternalListener(document, "focusin", (ev) => {
            if (ev.target.closest?.(".o-usl-dictation")) {
                return;
            }
            const next = dictationTarget(ev.target);
            if (next !== this.target && this.state.mode !== "idle") {
                this.destination = null;
            }
            this.setTarget(next);
        });
        useExternalListener(document, "input", (ev) => {
            if (this.state.mode === "idle" && !this.target?.isConnected) {
                this.target = dictationTarget(ev.target);
            }
            if (!this.target?.contains(ev.target)) {
                return;
            }
            if (this.state.mode !== "idle") {
                this.destination = null;
                this.position();
                return;
            }
            // Step aside while the writer types, and come back at the insertion point after a pause.
            this.state.typing = true;
            clearTimeout(this.typingTimer);
            this.typingTimer = setTimeout(() => {
                this.state.typing = false;
                this.position();
            }, 900);
        });
        useExternalListener(document, "selectionchange", () => this.position());
        useExternalListener(document, "focusout", (event) => {
            if (!event.relatedTarget && this.state.mode === "idle") {
                this.setTarget(null);
            }
        });
        // Escape leaves a dictation being recorded, not the form or dialog behind it. A finished
        // recording is never touched by it: Escape then belongs to whatever is open.
        useExternalListener(document, "keydown", (ev) => {
            if (ev.key === "Escape" && ["starting", "recording"].includes(this.state.mode)) {
                ev.preventDefault();
                ev.stopPropagation();
                this.cancel();
            } else if (ev.altKey && ev.shiftKey && ev.code === "KeyD" && !ev.repeat) {
                // Hands stay on the keyboard: the same keys start a dictation and end it.
                if (this.state.mode === "recording") {
                    ev.preventDefault();
                    this.stop();
                } else if (this.state.mode === "idle" && this.target) {
                    ev.preventDefault();
                    this.record();
                }
            }
        }, true);
        useExternalListener(window, "resize", () => this.position());
        useExternalListener(document, "scroll", () => this.position(), true);
        // A window sliding or growing into place moves the field without a scroll or resize:
        // follow it once the movement ends, or the microphone stays where the field was.
        useExternalListener(document, "transitionend", () => this.position(), true);
        useExternalListener(document, "animationend", () => this.position(), true);
        // Closing the page keeps what was said: a finished recording is already in this browser,
        // one still being recorded is stopped and kept now.
        useExternalListener(window, "pagehide", () => this.suspend());
        // Leaving with audio that is not safely kept asks first.
        useExternalListener(window, "beforeunload", (ev) => {
            if (this.unsafe()) {
                ev.preventDefault();
                ev.returnValue = "";
            }
        });
        onMounted(() => this.loadStored());
        onWillUnmount(() => {
            mounted = mounted === this ? null : mounted;
            clearTimeout(this.typingTimer);
            keptBus.removeEventListener("change", this.refreshStored);
            this.stopListening();
            const id = this.recordingId;
            this.suspend();
            if (id) {
                disownRecording(id); // nobody handles it any more: the next page offers it
            }
        });
    }
    /** Audio a reload would lose: a recording under way, or a finished one that is not in the browser's storage. */
    unsafe() {
        return Boolean(this.capture || (this.pendingAudio && !this.persisted) || this.spares.length || hasUnstoredRecordings(user.userId));
    }
    /**
     * The only copy of this recording is in memory (the browser could not store it) and the page is
     * busy: it stays here, with Download and Retry, until one is used. beforeunload counts it.
     */
    async releaseRecording(kept) {
        // The browser may still be writing it: only a failed write makes it a spare.
        const stored = kept.persistence ? await kept.persistence : kept.persisted;
        if (kept.file && !stored) {
            this.spareRecording(kept);
        } else {
            disownRecording(kept.id);
        }
    }
    spareRecording(kept) {
        this.spares = [...this.spares, kept];
        const release = () => {
            this.spares = this.spares.filter((spare) => spare !== kept);
            close();
        };
        const close = this.notify.add(
            uniqueMessage(_t("The recording from %s could not be kept in this browser. Download it or transcribe it again.", recordingTime(kept.at))),
            {
                type: "warning",
                sticky: true,
                buttons: [
                    { name: _t("Download audio"), onClick: () => downloadRecording(kept.file, kept.at) },
                    {
                        name: _t("Retry transcription"),
                        primary: true,
                        onClick: () => {
                            if (this.state.mode === "idle" && !this.pendingAudio && !this.state.recovered) {
                                release();
                                this.undiscard(kept);
                            } else {
                                this.notify.add(_t("Finish the current dictation first."), { type: "info" });
                            }
                        },
                    },
                ],
            }
        );
    }
    /** Stop and keep whatever is being recorded, and stop waiting for the worker. */
    suspend() {
        const capture = this.capture;
        if (capture) {
            this.capture = null;
            this.listening?.abort();
            const file = capture.finish();
            if (file) {
                keepRecording(this.entry(newRecordingId(), file, Date.now()));
            }
            this.reset();
        }
        this.request?.abort();
    }
    entry(id, blob, createdAt) {
        return { id, kind: "dictation", blob, createdAt, userId: user.userId };
    }
    /** The recordings kept in this browser that no screen is handling: the ones to offer again. */
    async loadStored() {
        const recoverable = [];
        const attachedDrafts = [];
        // Reads can overlap: only the latest one may write, or an old answer would hide a newer one.
        const turn = (this.loadTurn = (this.loadTurn || 0) + 1);
        const kept = await keptRecordings(user.userId);
        if (turn !== this.loadTurn) {
            return;
        }
        for (const entry of kept) {
            if (!this.hasPendingVoiceAttachment(entry)) {
                recoverable.push(entry);
            } else {
                attachedDrafts.push(entry);
            }
        }
        // A note waiting in a closed composer stays in view, stored or not: nobody should believe it was sent.
        // It can be downloaded, but it must not hide a recording that needs recovery.
        this.state.stored = [...recoverable, ...attachedDrafts].map(markRaw);
    }
    hasPendingVoiceAttachment(entry) {
        const store = this.env.services["mail.store"];
        return Boolean(entry.attachmentId && store?.["ir.attachment"]?.get(entry.attachmentId));
    }
    setTarget(element) {
        this.target = element;
        this.state.typing = false;
        this.position();
    }
    /**
     * Sit just above the insertion point, where the eyes already are, without taking any
     * room from the field: nothing in the form moves when the controls appear or grow.
     * In a search box, sit at its end instead: other controls are right above it.
     */
    position() {
        if (this.state.mode === "idle" && !this.target?.isConnected) {
            // Odoo may redraw a field while it keeps the focus: follow the element that has it now.
            const active = document.activeElement;
            this.target = active?.closest?.(".o-usl-dictation") ? null : dictationTarget(active);
        }
        const target = this.target?.isConnected ? this.target : null;
        const caret = target ? caretRect(target) : this.anchor;
        const box = target?.getBoundingClientRect();
        const shown = Boolean(caret && box && box.width && box.height && caret.top < innerHeight &&
            caret.top + caret.height > 0 && navigator.mediaDevices?.getUserMedia);
        if (shown) {
            this.anchor = caret;
            const size = this.root.el?.offsetHeight || 28;
            const width = this.root.el?.offsetWidth || size;
            // Grow upwards from the insertion point; go below it only when there is no room above.
            this.state.above = caret.top - size - 4 >= 4;
            this.state.x = Math.max(4, Math.min(innerWidth - width - 4, caret.left + 6));
            this.state.y = this.state.above ? caret.top - 4 : Math.min(innerHeight - size - 4, caret.top + caret.height + 4);
            const search = target?.closest(".o_searchview")?.getBoundingClientRect();
            this.state.inside = false;
            if (search) {
                // Above a search box are the buttons of the control panel or the navigation bar.
                // At rest the microphone sits at the free end of the box itself; the wider
                // controls, or a query that reaches that end, put it just below the box.
                this.state.above = false;
                // The end of the query counts, not the insertion point: Home or a click moves that one.
                const end = caretRect(target, target.value?.length).left;
                this.state.inside = this.state.mode === "idle" && box.right - width >= end + 4;
                this.state.x = this.state.inside ? box.right : Math.max(4, search.right - width);
                this.state.y = this.state.inside ? box.top + box.height / 2 : Math.min(innerHeight - size - 4, search.bottom + 4);
            }
        }
        if (this.state.mode !== "idle") {
            // The words heard so far are written in the field itself, where they will be inserted:
            // not in another field the writer moved to, nor once this one has scrolled away.
            // They stay where the text will go, wherever the writer then puts the insertion point.
            // A field that changed width has wrapped its text again, so the saved place is gone.
            // An unused recording retried at the start of a page has no field and no pinned place.
            const pin = this.pin;
            const line = pin && { height: pin.height, left: box?.left + pin.x - (target?.scrollLeft - pin.scrollLeft),
                top: box?.top + pin.y - (target?.scrollTop - pin.scrollTop) };
            const at = pin && shown && this.destination && target === this.origin && Math.abs(box.width - pin.width) < 1 && line.top + line.height / 2 > box.top &&
                line.top + line.height / 2 < box.bottom && line.left >= box.left && line.left <= box.right && captionBox(target, line, pin.host);
            this.state.caption = at ? `left:${at.left}px;top:${at.top}px;max-width:${at.width}px;height:${at.height}px;` +
                `font:${at.font};color:${at.color};background-color:${at.background}` : "";
        }
        const words = this.caption.el;
        this.state.clipped = Boolean(words && words.firstElementChild.offsetWidth > words.clientWidth);
        this.state.visible = shown;
        this.state.wanted = Boolean(target && wantsMicrophone(target));
    }
    setMode(mode) {
        this.state.mode = mode;
        this.settle();
    }
    /** Place everything now, and again once redrawn: the controls and the words change width. */
    settle() {
        this.position();
        requestAnimationFrame(() => requestAnimationFrame(() => this.position()));
    }
    /**
     * Escape or the cross while recording. What was said is kept and offered back for ten seconds:
     * pressing the wrong key must not cost the writer their words.
     */
    cancel() {
        const capture = this.capture;
        if (this.state.mode === "recording" && capture) {
            this.listening?.abort();
            this.capture = null;
            const file = capture.finish();
            if (file) {
                this.hold(file);
                this.discard();
                return;
            }
        }
        this.reset();
    }
    /** Back to rest. It never deletes kept audio: that is `discard`, which can be undone. */
    reset() {
        this.pendingAudio = null;
        this.recordingId = null;
        this.capture?.discard();
        this.capture = null;
        this.request?.abort();
        this.request = null;
        this.destination = null;
        this.listening?.abort();
        this.state.preview = "";
        this.state.reason = "busy";
        this.state.recovered = "";
        this.setMode("idle");
    }
    /** The recording is finished: keep it in this browser before anything is asked of the server. */
    async hold(file) {
        const id = (this.recordingId = newRecordingId());
        this.pendingAudio = file;
        this.recordedAt = Date.now();
        this.persisted = false;
        ownRecording(id);
        const kept = (this.persistence = keepRecording(this.entry(id, file, this.recordedAt)).then((ok) => {
            if (this.recordingId === id) {
                this.persisted = ok;
            }
            return ok;
        }));
        // A slow disk never makes the writer wait for the transcription.
        await Promise.race([kept, new Promise((resolve) => setTimeout(resolve, 1000))]);
    }
    /** The text is where it belongs: the audio is no longer needed. */
    release() {
        const id = this.recordingId;
        this.pendingAudio = null;
        this.recordingId = null;
        if (id) {
            forgetRecording(id);
        }
    }
    /** The audio itself, whatever state the server or the speech worker is in. */
    download(id) {
        const entry = id && this.state.stored.find((stored) => stored.id === id);
        if (entry) {
            downloadRecording(entry.blob, entry.createdAt);
        } else if (this.pendingAudio) {
            downloadRecording(this.pendingAudio, this.recordedAt);
        }
    }
    /** Discard the recording (or its transcript), with ten seconds to change one's mind. */
    discard(id) {
        const entry = id && this.state.stored.find((stored) => stored.id === id);
        if (id && (!entry || this.hasPendingVoiceAttachment(entry))) {
            return;
        }
        const kept = entry
            ? { id: entry.id, at: entry.createdAt }
            : { id: this.recordingId, at: this.recordedAt, file: this.pendingAudio, recovered: this.state.recovered,
                reason: this.state.reason, destination: this.destination, persisted: this.persisted,
                persistence: this.persistence };
        if (!kept.id) {
            this.reset();
            return;
        }
        const offer = () => offerUndo(this.notify, kept.at, {
            undo: () => this.undiscard(kept),
            expire: () => forgetRecording(kept.id),
        });
        if (entry) {
            this.state.stored = this.state.stored.filter((stored) => stored !== entry);
            // Only the tab that takes charge of an unused recording may delete it: another tab may be
            // retrying it. If it is not ours any more, the list just drops it.
            claimRecording(entry.id).then((won) => won && offer());
            return;
        }
        ownRecording(kept.id);
        this.reset();
        offer();
    }
    undiscard(kept) {
        if (kept.file && this.state.mode === "idle" && !this.pendingAudio && !this.state.recovered) {
            this.recordingId = kept.id;
            this.pendingAudio = kept.file;
            this.recordedAt = kept.at;
            // As safe as it was: a recording the browser could not store is not safe after Undo either.
            this.persisted = kept.persisted;
            kept.persistence?.then((ok) => {
                if (this.recordingId === kept.id) {
                    this.persisted = ok;
                }
            });
            this.destination = kept.destination;
            this.state.reason = kept.reason;
            this.state.recovered = kept.recovered;
            this.setMode(kept.recovered ? "idle" : "retry");
        } else {
            // Something else is under way. Safe in the browser: it waits with the other unused ones.
            // Not stored: this is the only copy, it stays in memory.
            this.releaseRecording(kept);
        }
    }
    async record() {
        if (this.state.mode !== "idle" || this.state.recovered || !this.target?.isConnected) {
            return;
        }
        this.origin = this.target;
        const caret = caretRect(this.target);
        const box = this.target.getBoundingClientRect();
        this.pin = { x: caret.left - box.left, y: caret.top - box.top, width: box.width, height: caret.height, host: typeHost(this.target),
            scrollLeft: this.target.scrollLeft, scrollTop: this.target.scrollTop };
        this.destination = captureTarget(this.target);
        const capture = markRaw(new VoiceCapture());
        this.capture = capture;
        this.setMode("starting");
        try {
            await capture.start(() => this.stop());
            if (this.capture === capture) {
                this.setMode("recording");
                this.listen(capture);
            }
        } catch {
            if (this.capture === capture) {
                this.reset();
                this.notify.add(_t("Check microphone access and try again."), { type: "warning" });
            }
        }
    }
    async transcribe(file, signal, preview = false) {
        return requestDictation(file, signal, preview);
    }
    /**
     * Write the last words heard in the field while the writer is still speaking: without it
     * they talk into silence until the end. One request at a time, on the last seconds only.
     */
    async listen(capture) {
        const listening = new AbortController();
        this.listening = listening;
        const live = () => this.capture === capture && this.state.mode === "recording" && !listening.signal.aborted;
        while (live()) {
            await new Promise((resolve) => setTimeout(resolve, 2000));
            const file = live() && capture.tail();
            if (!file) {
                continue;
            }
            try {
                const text = await this.transcribe(file, listening.signal, true);
                if (live() && text) {
                    this.state.preview = text;
                    this.settle();
                }
            } catch {
                // The preview is a comfort: the dictation itself is unaffected.
            }
        }
    }
    async stop() {
        if (this.state.mode !== "recording" || !this.capture) {
            return;
        }
        this.listening?.abort();
        const file = this.capture.finish();
        this.capture = null;
        if (!file) {
            this.reset();
            return;
        }
        // Not "recording" any more while the recording is being kept: a second Stop or an Escape
        // in that moment has nothing to stop or cancel.
        this.setMode("processing");
        await this.hold(file);
        await this.retry();
    }
    /** Send the kept recording for transcription again: the one on screen, or an unused one by its id. */
    async retry(id) {
        const entry = id && this.state.stored.find((stored) => stored.id === id);
        if (entry) {
            if (this.state.mode !== "idle" || this.pendingAudio || this.state.recovered) {
                return;
            }
            // The field the writer is in, before anything is waited for: taking the entry off the
            // list removes the button that was tapped, and a browser that gave it the focus then
            // blurs it, which forgets the field.
            const field = this.target?.isConnected ? this.target : null;
            this.state.stored = this.state.stored.filter((stored) => stored !== entry);
            // Another tab may have taken this recording since the list was drawn.
            if (!(await claimRecording(entry.id))) {
                return;
            }
            if (this.state.mode !== "idle" || this.pendingAudio || this.state.recovered) {
                disownRecording(entry.id); // the page got busy meanwhile: it waits with the others
                return;
            }
            if (entry.kind === "voice_note") {
                await this.attach(entry);
                return;
            }
            this.recordingId = entry.id;
            this.pendingAudio = entry.blob;
            this.recordedAt = entry.createdAt;
            this.persisted = true;
            // Into the field the writer is in, at its selection; else the text is offered for copying.
            this.destination = field?.isConnected ? captureTarget(field) : null;
            this.pin = null;
            field?.focus({ preventScroll: true });
        }
        if (!this.pendingAudio || this.request) {
            return;
        }
        if (this.state.mode === "retry" && this.destination && this.target?.isConnected) {
            // The retry button disappears while processing. Return focus so
            // the result can be inserted at the selection captured earlier.
            this.target.focus({ preventScroll: true });
        }
        this.setMode("processing");
        const request = new AbortController();
        this.request = request;
        try {
            const text = await this.transcribe(this.pendingAudio, request.signal);
            if (this.request !== request) {
                return;
            }
            this.state.reason = "busy";
            if (!text) {
                // The audio is still the writer's: it may be quiet speech or a bad microphone.
                this.state.reason = "silent";
            } else if (this.destination?.insert(text)) {
                this.release();
            } else {
                // The text waits in the panel, and the audio is kept until it has been copied.
                this.state.recovered = text;
            }
        } catch {
            // The recording stays for Retry and Download, in this tab and in this browser.
        } finally {
            if (this.request === request) {
                this.request = null;
                this.state.preview = "";
                this.setMode(this.pendingAudio && !this.state.recovered ? "retry" : "idle");
            }
        }
    }
    /** The writer stops waiting for the worker: the recording stays, ready for Retry. */
    stopWaiting() {
        if (this.state.mode !== "processing" || !this.request) {
            return;
        }
        this.request.abort();
        this.request = null;
        this.state.preview = "";
        this.state.reason = "busy";
        this.setMode("retry");
    }
    /** An unused voice note goes where it was recorded: the attachments of its record. */
    async attach(entry) {
        if (this.hasPendingVoiceAttachment(entry)) {
            disownRecording(entry.id);
            return;
        }
        if (await uploadVoiceNote(this.env, entry.destination, entry.blob)) {
            await forgetRecording(entry.id);
            this.notify.add(_t("Voice note attached to %s.", this.destinationName(entry)), { type: "success" });
        } else {
            disownRecording(entry.id); // native upload error already shown; restore the recovery actions
        }
    }
    collapseStored() {
        this.state.collapsed = true;
    }
    expandStored() {
        this.state.collapsed = false;
    }
    /**
     * The record a voice note was made for. The thread learns its name a moment after the composer
     * opens, so a note recorded at once may not have carried it: the store has it by now.
     */
    destinationName(entry) {
        const { model, id, name } = entry.destination || {};
        const thread = model && id && this.env.services["mail.store"]?.["mail.thread"]?.get({ model, id });
        return name || thread?.display_name || _t("the record");
    }
    get storedBody() {
        const [entry, ...others] = this.state.stored;
        let text;
        if (entry && this.hasPendingVoiceAttachment(entry)) {
            text = _t("This voice note is waiting in the message in progress on %s. Reopen “Send message” or “Log note” on that record to send it, or download the audio.", this.destinationName(entry));
        } else if (entry?.volatile) {
            text = _t("It could not be attached to %s. It is only kept in this tab: attach it or download it before closing the tab.", this.destinationName(entry));
        } else if (entry?.kind === "voice_note") {
            text = _t("It was not attached to %s. Your recording is kept.", this.destinationName(entry));
        } else {
            text = _t("Your recording is kept. Transcribe it again, or download it.");
        }
        return others.length ? `${text} ${_t("Other recordings are waiting.")}` : text;
    }
    get storedTitle() {
        const entry = this.state.stored[0];
        if (!entry) {
            return "";
        }
        const time = recordingTime(entry.createdAt);
        return entry.kind === "voice_note"
            ? _t("Voice note not sent (%s)", time)
            : _t("Unused dictation (%s)", time);
    }
    async copyText() {
        try {
            await navigator.clipboard.writeText(this.state.recovered);
            this.release();
            this.reset();
            this.notify.add(_t("Transcript copied."), { type: "success" });
        } catch {
            this.notify.add(_t("Select the transcript and copy it."), { type: "info" });
        }
    }
}
registry.category("main_components").add("usl_voice.FieldDictation", { Component: FieldDictation });
