import { expect, test } from "@odoo/hoot";

import { callOdoo, opened } from "@usl_knowledge/file/live_files";

const env = (answer) => ({ services: { orm: { silent: { call: answer } } } });
const refusal = (name) => async () => {
    throw { data: { name, message: "No" } };
};

test("a page asks to sign in only while the session has expired", async () => {
    const close = opened("1", { live: { setExpired: (expired) => expect.step(expired) } });
    const ask = (answer) => callOdoo(env(answer), "open_session", [[1]]).catch(({ denied, expired }) => ({ denied, expired }));

    expect(await ask(refusal("odoo.http.session.SessionExpiredException"))).toEqual({ denied: false, expired: true });
    expect.verifySteps([true]);
    // No answer tells nothing of the session.
    await ask(async () => {
        throw new Error("away");
    });
    expect.verifySteps([]);
    // Signed in again, and the project closed meanwhile.
    expect(await ask(refusal("odoo.exceptions.AccessError"))).toEqual({ denied: true, expired: false });
    expect.verifySteps([false]);
    close();
});
