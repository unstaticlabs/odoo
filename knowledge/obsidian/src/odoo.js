// Odoo as the person who linked this vault. The key never enters the vault's
// files: it stays in Obsidian's secret storage, on this device.
import { requestUrl } from "obsidian";

const SECRET = "usl-canvas-odoo-key";
const base64url = (bytes) => btoa(String.fromCharCode(...new Uint8Array(bytes))).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");

export class Odoo {
    constructor(app, settings) {
        this.app = app;
        this.settings = settings;
    }

    get linked() {
        return Boolean(this.app.secretStorage.getSecret(SECRET));
    }

    unlink() {
        this.app.secretStorage.setSecret(SECRET, "");
    }

    page(path) {
        return `${this.settings.url}/${path}`;
    }

    async call(route, params = {}) {
        const response = await requestUrl({
            url: this.page(`usl_knowledge/obsidian/${route}`),
            method: "POST",
            contentType: "application/json",
            headers: { Authorization: `Bearer ${this.app.secretStorage.getSecret(SECRET) || ""}` },
            body: JSON.stringify({ jsonrpc: "2.0", method: "call", params }),
            throw: false,
        });
        const { result, error } = response.status === 200 ? response.json : {};
        if (error) {
            const kind = error.data?.name?.split(".").pop();
            // Revoked or expired: a key that opens nothing is not worth keeping.
            kind === "Unauthorized" && this.unlink();
            throw Object.assign(new Error(error.data?.message || error.message), {
                refused: kind !== "Unauthorized",
                denied: ["AccessError", "MissingError", "Unauthorized"].includes(kind),
                unlinked: kind === "Unauthorized",
            });
        }
        if (response.status !== 200) {
            throw new Error(String(response.status));
        }
        return result;
    }

    canvas(id, method, ...args) {
        return this.call(`canvas/${id}/${method}`, { args });
    }

    /** The address where the person confirms, in the browser they use for Odoo. */
    async startLink(vault) {
        this.verifier = base64url(crypto.getRandomValues(new Uint8Array(32)));
        const challenge = base64url(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(this.verifier)));
        return this.page(`usl_knowledge/obsidian/link?${new URLSearchParams({ challenge, vault })}`);
    }

    async finishLink(code, device) {
        const key = await this.call("key", { code, verifier: this.verifier, device });
        this.verifier = null;
        this.app.secretStorage.setSecret(SECRET, key);
    }
}
