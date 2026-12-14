import { after, describe, expect, test } from "@odoo/hoot";
import { advanceTime, animationFrame, Deferred } from "@odoo/hoot-mock";
import { waitUntil } from "@odoo/hoot-dom";
import { onRpc, patchWithCleanup } from "@web/../tests/web_test_helpers";
import { user } from "@web/core/user";
import {
    click, contains, defineMailModels, openFormView, start, startServer,
} from "@mail/../tests/mail_test_helpers";
import { Composer } from "@mail/core/common/composer";
import { AttachmentUploadService } from "@mail/core/common/attachment_upload_service";
import { VoiceCapture } from "@usl_voice/capture";
import { forgetRecording, keepRecording, keptRecordings } from "@usl_voice/recording_store";
import "@usl_voice/chatter";

describe.current.tags("desktop");
defineMailModels();

const clip = () => new File(["synthetic-voice-note"], "Voice.mp3", { type: "audio/mpeg" });

/** No microphone in the tests: the recorder starts at once and stops with a file. */
const composers = [];
function fakeMicrophone() {
    patchWithCleanup(VoiceCapture.prototype, {
        async start() {},
        finish() {
            return clip();
        },
    });
    if (!navigator.mediaDevices?.getUserMedia) {
        patchWithCleanup(navigator, { mediaDevices: { getUserMedia: async () => {} } });
    }
}

/** The upload goes through the native service: what it is given, and what it answers, is the contract. */
function fakeUploads(answers, { replacePending = false } = {}) {
    const uploads = [];
    patchWithCleanup(AttachmentUploadService.prototype, {
        async upload(thread, composer, file, options) {
            uploads.push({ model: thread.model, id: thread.id, composer: Boolean(composer), file, voice: options?.voice });
            const attachments = (composer || thread).store["ir.attachment"];
            const pending = replacePending && attachments.insert({ id: -1, name: "Voice.mp3", mimetype: "audio/mpeg" });
            if (pending) {
                composer.attachments.push(pending);
            }
            if (!(await answers.shift())) {
                return undefined;
            }
            const attachment = attachments.insert({ id: 9001, name: "Voice.mp3", mimetype: "audio/mpeg" });
            if (pending) {
                // The native uploader replaces a temporary attachment without changing the list length.
                composer.attachments[composer.attachments.indexOf(pending)] = attachment;
            } else {
                composer?.attachments.push(attachment);
            }
            return attachment;
        },
    });
    return uploads;
}

/** Start from, and leave, an empty browser storage: the tests share one. */
function wipeStorage() {
    return new Promise((resolve) => {
        const request = indexedDB.deleteDatabase("usl_voice");
        request.onsuccess = request.onerror = request.onblocked = () => resolve();
    });
}

/** Hoot's navigator.locks grants and holds nothing: take the browser's own (an iframe reaches it). */
function realLocks() {
    const frame = document.createElement("iframe");
    document.body.append(frame);
    after(() => frame.remove());
    patchWithCleanup(navigator, { locks: frame.contentWindow.navigator.locks });
}

async function openNote() {
    realLocks();
    await wipeStorage();
    after(wipeStorage);
    patchWithCleanup(Composer.prototype, {
        setup() {
            super.setup();
            composers.push(this);
        },
    });
    const pyEnv = await startServer();
    const partnerId = pyEnv["res.partner"].create({ name: "Jane Roe" });
    await start();
    await openFormView("res.partner", partnerId);
    await click("button:text('Log note')");
    return partnerId;
}

async function record() {
    await click("button[aria-label='Record a voice note']");
    await contains(".o-usl-voice-bar button[aria-label='Stop and preview']");
}

async function stop() {
    await click(".o-usl-voice-bar button[aria-label='Stop and preview']");
}

test("a failed upload keeps the voice note, with Retry and Download", async () => {
    fakeMicrophone();
    const uploads = fakeUploads([false, true]);
    const partnerId = await openNote();
    await record();
    await stop();
    await contains(".o-usl-voice-bar:contains('Voice note not uploaded.')");
    await contains(".o-usl-voice-bar:contains('Your recording is kept.')");
    await contains(".o-usl-voice-bar button:contains('Download audio')");
    // The recording is also in this browser: a reload now loses nothing.
    expect(uploads.length).toBe(1);
    expect(uploads[0]).toMatchObject({ model: "res.partner", id: partnerId, composer: true, voice: true });

    await click(".o-usl-voice-bar button:contains('Retry upload')");
    await contains(".o-usl-voice-bar", { count: 0 });
    expect(uploads.length).toBe(2);
    expect(uploads[1].file).toBe(uploads[0].file);
    // The server only holds a pending attachment of the composer: the browser keeps its copy
    // (handled by the composer) until the message is posted.
    await animationFrame();
    expect(Boolean(composers.at(-1).uslPending.kept.id)).toBe(true);
});

test("an uploaded voice note stays kept when the composer closes before Send", async () => {
    // The pending attachment is deleted by Odoo a day later if no message carries it, and a reload
    // loses the composer: the recording must still be offered at the next page.
    fakeMicrophone();
    const uploads = fakeUploads([true]);
    await openNote();
    await record();
    await stop();
    await contains(".o-usl-voice-bar", { count: 0 });
    expect(uploads.length).toBe(1);
    expect(await keptRecordings(user.userId)).toEqual([]); // the composer handles it
    await click("button:text('Log note')"); // closed without sending
    await contains(".o-mail-Composer", { count: 0 });
    await animationFrame();
    const entries = await keptRecordings(user.userId);
    expect(entries.length).toBe(1);
    expect(entries[0].kind).toBe("voice_note");
});

test("a note waiting in the closed composer stays on screen, with the record named, even when storage works", async () => {
    fakeMicrophone();
    fakeUploads([true]);
    await openNote();
    after(async () => {
        for (const entry of await keptRecordings(user.userId)) {
            await forgetRecording(entry.id);
        }
    });
    await record();
    await stop();
    await contains(".o-usl-voice-bar", { count: 0 });
    await click("button:text('Log note')"); // closed without sending
    await contains(".o-mail-Composer", { count: 0 });
    await contains(".o-usl-stored:contains('Voice note not sent')");
    await contains(".o-usl-stored:contains('This voice note is waiting in the message in progress on Jane Roe.')");
    await contains(".o-usl-stored:contains('Reopen “Send message” or “Log note” on that record to send it, or download the audio.')");
    expect(".o-usl-stored button[data-usl-action='download']").toHaveCount(1);
    expect(".o-usl-stored button[data-usl-action='discard']").toHaveCount(0);
    expect(".o-usl-stored button[data-usl-action='retry']").toHaveCount(0);
    // Reopening the composer takes the note back: the panel goes away.
    await click("button:text('Log note')");
    await contains(".o-mail-Composer");
    await contains(".o-usl-stored", { count: 0 });
    // Posting empties the composer's attachments: the browser copy goes with it.
    const reopened = composers.at(-1);
    await waitUntil(() => reopened.uslPending);
    reopened.props.composer.attachments.length = 0;
    await waitUntil(() => !reopened.uslPending);
    await waitForKeptVoiceNotes(0);
});

test("a note recorded before the record's name arrived still names the record", async () => {
    // The thread learns its name a moment after the composer opens: on a slow machine the writer
    // can record before that. The panel then reads the name from the store when it is shown.
    fakeMicrophone();
    fakeUploads([true]);
    await openNote();
    after(forgetKeptVoiceNotes);
    const thread = composers.at(-1).thread;
    const name = thread.display_name;
    thread.display_name = "";
    await record();
    await stop();
    await contains(".o-usl-voice-bar", { count: 0 });
    thread.display_name = name;
    await click("button:text('Log note')"); // closed without sending
    await contains(".o-mail-Composer", { count: 0 });
    await contains(".o-usl-stored:contains('This voice note is waiting in the message in progress on Jane Roe.')");
});

test("a note that could not be attached or stored says it lives only in this tab, and names the record", async () => {
    fakeMicrophone();
    fakeUploads([false]);
    await openNote();
    patchWithCleanup(indexedDB, { open() { throw Error("no storage"); } });
    after(async () => {
        for (const entry of await keptRecordings(user.userId)) {
            await forgetRecording(entry.id);
        }
    });
    await record();
    await stop();
    await contains(".o-usl-voice-bar:contains('Voice note not uploaded.')");
    await click("button:text('Log note')");
    await contains(".o-mail-Composer", { count: 0 });
    await contains(".o-usl-stored:contains('Voice note not sent')");
    await contains(".o-usl-stored:contains('It could not be attached to Jane Roe. It is only kept in this tab: attach it or download it before closing the tab.')");
    expect(".o-usl-stored:contains('Voice note not used')").toHaveCount(0);
    for (const entry of await keptRecordings(user.userId)) {
        await forgetRecording(entry.id); // the in-memory copy outlives the test otherwise
    }
    await contains(".o-usl-stored", { count: 0 });
});

test("a voice note that left the composer with its message, or was removed, is forgotten", async () => {
    fakeMicrophone();
    fakeUploads([true]);
    await openNote();
    await record();
    await stop();
    await contains(".o-usl-voice-bar", { count: 0 });
    const composer = composers.at(-1);
    expect(composer.uslPending).not.toBe(null);
    // Posting a message (or removing the attachment) empties the composer's attachments.
    composer.props.composer.attachments.length = 0;
    await animationFrame();
    await animationFrame();
    expect(composer.uslPending).toBe(null);
    await click("button:text('Log note')");
    await contains(".o-mail-Composer", { count: 0 });
    await waitForKeptVoiceNotes(0); // forgotten once the browser has finished with it
});

test("a voice note recorded for a record is uploaded to it after the writer moved on", async () => {
    fakeMicrophone();
    const uploads = fakeUploads([true]);
    const partnerId = await openNote();
    await record();
    const composer = composers.at(-1);
    // The recording was made for another record than the one the composer shows when it stops:
    // what the composer saved when it started is where the voice note goes.
    expect(composer.uslVoiceDestination).toMatchObject({ model: "res.partner", id: partnerId });
    composer.uslVoiceDestination = { model: "res.partner", id: partnerId + 1000, name: "Elsewhere" };
    await stop();
    await animationFrame();
    expect(uploads.length).toBe(1);
    // Not dropped, and not attached to the record now on screen: to the record it was recorded for.
    expect(uploads[0]).toMatchObject({ model: "res.partner", id: partnerId + 1000, composer: false, voice: true });
    // The upload resolves before the browser store forgets the recording: wait for it.
    await waitForKeptVoiceNotes(0);
});

test("closing the composer while recording stops and keeps the voice note", async () => {
    fakeMicrophone();
    const uploads = fakeUploads([true]);
    const partnerId = await openNote();
    await record();
    // The same button closes the composer.
    await click("button:text('Log note')");
    await contains(".o-mail-Composer", { count: 0 });
    await animationFrame();
    expect(uploads.length).toBe(1);
    expect(uploads[0]).toMatchObject({ model: "res.partner", id: partnerId, composer: false, voice: true });
});

test("a voice note that cannot be uploaded after the composer closed is offered again", async () => {
    fakeMicrophone();
    const uploads = fakeUploads([false]);
    await openNote();
    await record();
    await click("button:text('Log note')");
    await contains(".o-mail-Composer", { count: 0 });
    await animationFrame();
    expect(uploads.length).toBe(1);
    const entries = await keptRecordings(user.userId);
    expect(entries.length).toBe(1);
    expect(entries[0].kind).toBe("voice_note");
    expect(entries[0].destination).toMatchObject({ model: "res.partner" });
});

test("cancelling a voice note while recording can be undone", async () => {
    fakeMicrophone();
    const uploads = fakeUploads([true]);
    await openNote();
    await record();
    await click(".o-usl-voice-bar button[aria-label='Discard recording']");
    await contains(".o_notification:contains('discarded')");
    expect(uploads.length).toBe(0);
    await click(".o_notification button:contains('Undo')");
    await animationFrame();
    expect(uploads.length).toBe(1);
});

test("a discarded voice note is freed when the time is up", async () => {
    fakeMicrophone();
    fakeUploads([true]);
    await openNote();
    await record();
    await click(".o-usl-voice-bar button[aria-label='Discard recording']");
    await contains(".o_notification:contains('discarded')");
    await advanceTime(11_000);
    await contains(".o_notification", { count: 0 });
    await animationFrame();
    expect(await keptRecordings(user.userId)).toEqual([]);
});

test("Undo does not take over a recording that was started since", async () => {
    fakeMicrophone();
    const uploads = fakeUploads([true]);
    await openNote();
    await record();
    await click(".o-usl-voice-bar button[aria-label='Discard recording']");
    await contains(".o_notification:contains('discarded')");
    // The writer starts another voice note, then remembers the first and presses Undo.
    await record();
    await click(".o_notification button:contains('Undo')");
    await animationFrame();
    expect(composers.at(-1).uslVoice.mode).toBe("recording");
    expect(uploads.length).toBe(0);
    await contains(".o-usl-voice-bar button[aria-label='Stop and preview']");
    // The new recording still stops and uploads.
    await stop();
    await contains(".o-usl-voice-bar", { count: 0 });
    expect(uploads.length).toBe(1);
    // The undone one is not lost: it is offered as an unused voice note.
    const entries = await keptRecordings(user.userId);
    expect(entries.length).toBe(1);
    expect(entries[0].kind).toBe("voice_note");
});

test("leaving the page asks first while a voice note is failed or pending and not stored", async () => {
    fakeMicrophone();
    fakeUploads([false]);
    await openNote();
    const leave = () => {
        const event = new Event("beforeunload", { cancelable: true });
        window.dispatchEvent(event);
        return event.defaultPrevented;
    };
    expect(leave()).toBe(false);
    await record();
    expect(leave()).toBe(true); // being recorded
    await stop();
    await contains(".o-usl-voice-bar:contains('Voice note not uploaded.')");
    const composer = composers.at(-1);
    await waitUntil(() => composer.uslKept.persisted);
    expect(leave()).toBe(false); // failed, but safe in the browser's storage
    composer.uslKept.persisted = false; // the browser could not store it
    expect(leave()).toBe(true);
    composer.uslKept.persisted = true;
    expect(leave()).toBe(false);
});

test("closing the page while recording a voice note keeps it for the next page", async () => {
    fakeMicrophone();
    const uploads = fakeUploads([true]);
    const partnerId = await openNote();
    await record();
    window.dispatchEvent(new Event("pagehide"));
    let entries = [];
    for (let turn = 0; turn < 20 && !entries.length; turn++) {
        await advanceTime(50);
        entries = await keptRecordings(user.userId);
    }
    expect(entries.length).toBe(1);
    expect(entries[0].kind).toBe("voice_note");
    expect(entries[0].destination).toMatchObject({ model: "res.partner", id: partnerId });
    expect(composers.at(-1).uslVoice.mode).toBe("idle");
    expect(uploads.length).toBe(0);
});

async function waitForKeptVoiceNotes(count) {
    for (let round = 0; round < 20; round++) {
        if ((await keptRecordings(user.userId)).length === count) {
            return;
        }
        await advanceTime(50);
    }
    expect((await keptRecordings(user.userId)).length).toBe(count);
}

/**
 * Forget what a test left kept. A recording whose upload gave up is released a moment later, and
 * until then it is not listed: waiting for it keeps it from leaking into the next test.
 */
async function forgetKeptVoiceNotes() {
    for (let round = 0; round < 40; round++) {
        const entries = await keptRecordings(user.userId);
        if (entries.length) {
            for (const entry of entries) {
                await forgetRecording(entry.id);
            }
            return;
        }
        await advanceTime(50);
    }
}

test("closing the composer during upload keeps the reload warning", async () => {
    fakeMicrophone();
    let finishUpload;
    const upload = new Promise((resolve) => { finishUpload = resolve; });
    const uploads = fakeUploads([upload]);
    await openNote();
    patchWithCleanup(indexedDB, { open() { throw Error("no storage"); } });
    try {
        await record();
        await click("button:text('Log note')");
        await contains(".o-mail-Composer", { count: 0 });
        expect(uploads.length).toBe(1);
        const event = new Event("beforeunload", { cancelable: true });
        window.dispatchEvent(event);
        expect(event.defaultPrevented).toBe(true);
    } finally {
        finishUpload(false);
        await forgetKeptVoiceNotes();
    }
});

test("failed native voice uploads show one notice and keep the audio recoverable", async () => {
    fakeMicrophone();
    await openNote();
    patchWithCleanup(indexedDB, { open() { throw Error("no storage"); } });
    const first = new Deferred();
    let uploads = 0;
    const unavailable = () => new Response("<p>Upload temporarily unavailable</p>", { status: 503 });
    after(async () => {
        first.resolve(unavailable());
        for (const entry of await keptRecordings(user.userId)) {
            await forgetRecording(entry.id);
        }
    });
    onRpc("/mail/attachment/upload", () => ++uploads === 1 ? first : unavailable());

    await record();
    await stop();
    await waitUntil(() => uploads === 1);
    await click("button:text('Log note')");
    await contains(".o-mail-Composer", { count: 0 });
    first.resolve(unavailable());

    const recovery = ".o-usl-stored";
    await contains(`${recovery} button[data-usl-action='download']`);
    const [entry] = await keptRecordings(user.userId);
    expect(await entry.blob.text()).toBe("synthetic-voice-note");
    await contains(".o_notification:contains('Upload temporarily unavailable')");
    expect(".o_notification").toHaveCount(1);
    await click(".o_notification_close");
    await contains(".o_notification", { count: 0 });

    await click(`${recovery} button[data-usl-action='retry']`);
    await waitUntil(() => uploads === 2);
    await contains(".o_notification:contains('Upload temporarily unavailable')");
    await contains(`${recovery} button[data-usl-action='download']`);
    expect(uploads).toBe(2);
    expect(".o_notification").toHaveCount(1);
    await waitForKeptVoiceNotes(1);
    const [retry] = await keptRecordings(user.userId);
    expect(retry.id).toBe(entry.id);
    const reload = new Event("beforeunload", { cancelable: true });
    window.dispatchEvent(reload);
    expect(reload.defaultPrevented).toBe(true);
});

test("two unstored voice notes stay recoverable after closing their composers", async () => {
    fakeMicrophone();
    const uploads = fakeUploads([false, false, true, true]);
    await openNote();
    patchWithCleanup(indexedDB, {
        open() {
            throw Error("no storage");
        },
    });
    after(async () => {
        for (const entry of await keptRecordings(user.userId)) {
            await forgetRecording(entry.id);
        }
    });
    for (let i = 0; i < 2; i++) {
        if (i) {
            await click("button:text('Log note')");
        }
        await record();
        await click("button:text('Log note')");
        await contains(".o-mail-Composer", { count: 0 });
        await waitForKeptVoiceNotes(i + 1);
    }
    const leave = () => {
        const event = new Event("beforeunload", { cancelable: true });
        window.dispatchEvent(event);
        return event.defaultPrevented;
    };
    expect(leave()).toBe(true);
    const entries = await keptRecordings(user.userId);
    expect(new Set(entries.map((entry) => entry.id)).size).toBe(2);
    const attach = ".o-usl-stored button[data-usl-action='retry']";
    const firstId = document.querySelector(attach).dataset.uslId;
    const secondId = entries.find((entry) => entry.id !== firstId).id;
    await click(attach);
    await click(`${attach}[data-usl-id="${secondId}"]`);
    await waitUntil(() => uploads.length === 4 && !leave());
    await waitForKeptVoiceNotes(0);
    expect(uploads.length).toBe(4);
    expect(leave()).toBe(false);
});

test("Undo of a note the browser could not store, with the composer busy, keeps the only copy", async () => {
    fakeMicrophone();
    const uploads = fakeUploads([true]);
    await openNote();
    // The browser cannot store anything: the note exists only in memory.
    patchWithCleanup(indexedDB, {
        open() {
            throw Error("no storage");
        },
    });
    await record();
    await click(".o-usl-voice-bar button[aria-label='Discard recording']");
    await contains(".o_notification:contains('discarded')");
    await record(); // the composer is busy again
    await click(".o_notification button:contains('Undo')");
    await contains(".o-usl-stored:contains('It could not be attached to Jane Roe.')");
    expect((await keptRecordings(user.userId)).length).toBe(1);
    expect(uploads.length).toBe(0);
    // It can still be uploaded to its record, without the composer.
    await click(".o-usl-stored button:text('Attach to the record')");
    await waitUntil(() => uploads.length === 1);
    expect(uploads[0]).toMatchObject({ model: "res.partner", composer: false, voice: true });
    await waitForKeptVoiceNotes(0);
});

test("a pending draft attachment can only be discarded from the composer", async () => {
    fakeMicrophone();
    fakeUploads([true]);
    await openNote();
    patchWithCleanup(indexedDB, { open() { throw Error("no storage"); } });
    await record();
    await stop();
    await contains(".o-usl-voice-bar", { count: 0 });
    await click("button:text('Log note')");
    await contains(".o-mail-Composer", { count: 0 });
    await contains(".o-usl-stored button[data-usl-action='download']");
    expect(".o-usl-stored button[data-usl-action='discard']").toHaveCount(0);
    const [entry] = await keptRecordings(user.userId);
    expect(entry.attachmentId).toBe(9001);
    await forgetRecording(entry.id);
});

test("a newer draft attachment does not block recovering an older failed recording", async () => {
    fakeMicrophone();
    const uploads = fakeUploads([false, true, true]);
    await openNote();
    patchWithCleanup(indexedDB, { open() { throw Error("no storage"); } });
    after(async () => {
        for (const entry of await keptRecordings(user.userId)) {
            await forgetRecording(entry.id);
        }
    });

    // Closing while recording uploads directly to the record, which fails.
    await record();
    await click("button:text('Log note')");
    await contains(".o-mail-Composer", { count: 0 });
    await waitForKeptVoiceNotes(1);
    const [older] = await keptRecordings(user.userId);
    await advanceTime(1000);

    // The newer note uploads successfully, but still belongs to the draft.
    await click("button:text('Log note')");
    await record();
    await stop();
    await contains(".o-usl-voice-bar", { count: 0 });
    await click("button:text('Log note')");
    await contains(".o-mail-Composer", { count: 0 });
    await waitForKeptVoiceNotes(2);
    expect((await keptRecordings(user.userId))[0].attachmentId).toBe(9001);
    await contains(".o-usl-stored:contains('Other recordings are waiting.')");
    const attach = `.o-usl-stored button[data-usl-action='retry'][data-usl-id="${older.id}"]`;
    await click(attach);
    await waitUntil(() => uploads.length === 3);
    await contains(".o-usl-stored:contains('waiting in the message in progress on Jane Roe.')");
    const [remaining] = await keptRecordings(user.userId);
    expect(remaining.attachmentId).toBe(9001);
});

test("a reopened composer adopts an attachment whose upload finishes later", async () => {
    fakeMicrophone();
    let finishUpload;
    const upload = new Promise((resolve) => { finishUpload = resolve; });
    const uploads = fakeUploads([upload], { replacePending: true });
    await openNote();
    patchWithCleanup(indexedDB, { open() { throw Error("no storage"); } });
    after(async () => {
        for (const entry of await keptRecordings(user.userId)) {
            await forgetRecording(entry.id);
        }
    });
    await record();
    await stop();
    await waitUntil(() => uploads.length === 1);
    await click("button:text('Log note')");
    await contains(".o-mail-Composer", { count: 0 });
    await click("button:text('Log note')");
    await contains(".o-mail-Composer");
    const reopened = composers.at(-1);
    expect(reopened.props.composer.attachments.map(({ id }) => id)).toEqual([-1]);
    finishUpload(true);
    await waitUntil(() => reopened.uslPending?.attachmentId === 9001);
    expect(reopened.props.composer.attachments.map(({ id }) => id)).toEqual([9001]);
    reopened.props.composer.attachments.length = 0;
    await waitUntil(() => !reopened.uslPending);
    await waitForKeptVoiceNotes(0);
});

test("removing a pending attachment before the closed composer releases it discards only that voice note", async () => {
    fakeMicrophone();
    const upload = new Deferred();
    const saveMetadata = new Deferred();
    after(() => saveMetadata.resolve());
    const uploads = fakeUploads([upload], { replacePending: true });
    let removedAttachment;
    onRpc("/mail/attachment/delete", async (request) => {
        const { params } = await request.json();
        removedAttachment = params.attachment_id;
        return true;
    });
    const partnerId = await openNote();
    await keepRecording({
        id: "voice-for-another-record", kind: "voice_note", blob: clip(), userId: user.userId,
        createdAt: Date.now(), destination: { model: "res.partner", id: partnerId + 1 },
    });
    await record();
    await stop();
    await waitUntil(() => uploads.length === 1);
    const original = composers.at(-1).uslKept;
    original.saving = original.saving.then(() => saveMetadata);

    await click("button:text('Log note')");
    await contains(".o-mail-Composer", { count: 0 });
    await click("button:text('Log note')");
    await contains(".o-mail-Composer");
    upload.resolve(true);
    const reopened = composers.at(-1);
    await waitUntil(() => reopened.props.composer.attachments[0]?.id === 9001);
    await reopened.props.composer.attachments[0].remove();
    expect(removedAttachment).toBe(9001);

    saveMetadata.resolve();
    await original.saving;
    await waitUntil(async () => {
        const { held } = await navigator.locks.query();
        return !held.some(({ name }) => name === `usl-voice-${original.id}`);
    });
    await animationFrame();
    expect((await keptRecordings(user.userId)).map(({ id }) => id)).toEqual(["voice-for-another-record"]);
    expect(uploads.length).toBe(1);
});

test("a composer opened again for the record takes its pending voice note back", async () => {
    fakeMicrophone();
    fakeUploads([true]);
    await openNote();
    await record();
    await stop();
    await contains(".o-usl-voice-bar", { count: 0 });
    const first = composers.at(-1);
    await first.uslPending.kept.saving; // the entry knows its pending attachment now
    await click("button:text('Log note')"); // closed without sending
    await contains(".o-mail-Composer", { count: 0 });
    // The attachment is still the composer's in this page: no "not attached" offer, no duplicate,
    // only the reminder that the note waits in the message.
    await contains(".o-usl-stored:contains('waiting in the message in progress on Jane Roe.')");
    expect(".o-usl-stored button[data-usl-action='retry']").toHaveCount(0);
    // Opened again, the composer holds the attachment and the note is its own again.
    await click("button:text('Log note')");
    await contains(".o-mail-Composer");
    await contains(".o-usl-stored", { count: 0 });
    const second = composers.at(-1);
    await waitUntil(() => second.uslPending);
    expect(second.uslPending.attachmentId).toBe(9001);
    // Posting (which empties the composer's attachments) is the end of the browser copy.
    second.props.composer.attachments.length = 0;
    await animationFrame();
    await animationFrame();
    expect(second.uslPending).toBe(null);
    await click("button:text('Log note')");
    await contains(".o-mail-Composer", { count: 0 });
    expect(await keptRecordings(user.userId)).toEqual([]);
});
