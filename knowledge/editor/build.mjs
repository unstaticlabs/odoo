import { copyFile, rename } from "node:fs/promises";

import { build } from "esbuild";

const common = {
    bundle: true,
    minify: true,
    target: ["es2022"],
    jsx: "automatic",
    define: { "process.env.NODE_ENV": '"production"' },
    legalComments: "linked",
    logLevel: "info",
};

// One self-contained file per host, from exactly the same editor.
await build({
    ...common,
    entryPoints: ["src/index.jsx"],
    outfile: "../../custom-addons/usl_knowledge/static/lib/canvas_editor/canvas_editor.js",
    format: "iife",
    globalName: "USLCanvasEditor",
});
await build({
    ...common,
    entryPoints: ["../obsidian/src/main.js"],
    outfile: "../obsidian/dist/main.js",
    format: "cjs",
    external: ["obsidian", "@codemirror/*", "@lezer/common", "@lezer/highlight", "@lezer/lr"],
});
// The three files Obsidian expects in .obsidian/plugins/usl-canvas/.
await rename("../obsidian/dist/main.css", "../obsidian/dist/styles.css");
await copyFile("../obsidian/manifest.json", "../obsidian/dist/manifest.json");
