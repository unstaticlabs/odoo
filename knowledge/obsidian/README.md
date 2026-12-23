# USL Canvas for Obsidian

Opens a shared `.canvas` file in the same live editor as Odoo. The file stays a
plain JSON Canvas file; the live service writes it and commits it in Git.

- **Build:** `npm run build` in `knowledge/editor` writes `dist/`. Copy its
  `main.js`, `styles.css` and `manifest.json` to
  `<vault>/.obsidian/plugins/usl-canvas/`.
- **Files:** a shared folder keeps the name it has in Odoo. In a Git
  repository, as a submodule or as a clone, it may sit deeper in the vault. Its
  images then show in the live view only: Obsidian's own canvas looks for them
  from the root of the vault.
- **Link:** the plugin opens Odoo in the browser, where the person confirms.
  Odoo returns a native API key limited to the canvas routes. The key stays in
  Obsidian's secret storage, never in the vault, and can be revoked in Odoo.
- **Live service:** add `app://obsidian.md` to `USL_KNOWLEDGE_ALLOWED_ORIGINS`,
  or images do not load.
- **Obsidian's own canvas** still opens the file from the button at the top of
  the tab. It keeps the Odoo links, but two people should not use it at once.
