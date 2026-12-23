{
    "name": "USL Knowledge",
    "summary": "Shared canvases kept as Obsidian files, with live Odoo cards",
    "version": "saas~19.3.0.3.0",
    "category": "Productivity",
    "author": "Unstatic Labs",
    "license": "LGPL-3",
    "depends": ["mail_tracking", "project", "web"],
    "data": [
        "security/ir.model.access.csv",
        "security/usl_knowledge_security.xml",
        "views/obsidian_templates.xml",
        "views/usl_knowledge_views.xml",
        "views/project_views.xml",
        "views/knowledge_repository_views.xml",
        "data/ir_cron.xml",
    ],
    "assets": {
        "web.assets_backend": [
            "usl_knowledge/static/src/**/*",
        ],
        "web.assets_unit_tests": [
            "usl_knowledge/static/tests/record_dialog.test.js",
        ],
        # Built from knowledge/editor; loaded only when a canvas is opened.
        "usl_knowledge.assets_canvas_editor": [
            "usl_knowledge/static/lib/canvas_editor/canvas_editor.js",
            "usl_knowledge/static/lib/canvas_editor/canvas_editor.css",
        ],
    },
    "application": True,
    "installable": True,
}
