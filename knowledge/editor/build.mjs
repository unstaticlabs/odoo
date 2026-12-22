import { build } from "esbuild";

// One self-contained file, so Odoo and Obsidian load exactly the same editor.
await build({
    entryPoints: ["src/index.jsx"],
    outfile: "../../custom-addons/usl_knowledge/static/lib/canvas_editor/canvas_editor.js",
    bundle: true,
    minify: true,
    format: "iife",
    globalName: "USLCanvasEditor",
    target: ["es2022"],
    jsx: "automatic",
    define: { "process.env.NODE_ENV": '"production"' },
    legalComments: "linked",
    logLevel: "info",
});
