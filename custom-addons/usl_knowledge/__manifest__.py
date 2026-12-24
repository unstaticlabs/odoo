{
    "name": "USL Knowledge",
    "summary": "Shared notes and canvases kept as Obsidian files, with live Odoo records",
    "version": "saas~19.3.0.7.0",
    "category": "Productivity",
    "author": "Unstatic Labs",
    "license": "LGPL-3",
    "depends": ["mail_tracking", "project", "usl_home", "web"],
    "data": [
        "security/ir.model.access.csv",
        "security/usl_knowledge_security.xml",
        "views/obsidian_templates.xml",
        "views/usl_knowledge_views.xml",
        "views/project_views.xml",
        "views/knowledge_repository_views.xml",
        "data/ir_cron.xml",
        "data/canvas_view.xml",
    ],
    "assets": {
        "web.assets_backend": [
            "usl_knowledge/static/src/**/*",
        ],
        "web.assets_unit_tests": [
            "usl_knowledge/static/tests/**/*.test.js",
        ],
        # Built from knowledge/editor; loaded only when a canvas is opened.
        "usl_knowledge.assets_canvas_editor": [
            "usl_knowledge/static/lib/canvas_editor/canvas_editor.js",
            "usl_knowledge/static/lib/canvas_editor/canvas_editor.css",
        ],
    },
    "uninstall_hook": "uninstall_hook",
    "application": True,
    "installable": True,
}
