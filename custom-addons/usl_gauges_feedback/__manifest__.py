{
    "name": "USL Gauges Feedback",
    "summary": "Receive feedback from the Gauges app as cards on one board",
    "version": "saas~19.3.1.0.0",
    "category": "Services/Project",
    "author": "Unstatic Labs",
    "license": "LGPL-3",
    "depends": ["base_setup", "project"],
    "external_dependencies": {"python": ["python-jose"]},
    "data": [
        "security/intake_security.xml",
        "security/ir.model.access.csv",
        "data/project_tags.xml",
        "views/res_config_settings_views.xml",
    ],
    "uninstall_hook": "_uninstall_hook",
    "installable": True,
}
