{
    "name": "USL Home",
    "summary": "Personalized launcher and operational attention cockpit",
    "version": "saas~19.3.1.0.21",
    "category": "Productivity",
    "author": "Unstatic Labs",
    "license": "LGPL-3",
    "depends": ["web", "mail", "contacts", "usl_project"],
    "data": [
        "security/ir.model.access.csv",
        "security/usl_home_security.xml",
        "data/discuss_channel.xml",
        "views/usl_home_views.xml",
        "data/project_contact_search_cron.xml",
        "data/task_message_search_cron.xml",
        "data/task_meaning_search_cron.xml",
        "views/project_contact_search_views.xml",
    ],
    "assets": {
        "web.assets_backend": [
            "usl_home/static/src/activities/**/*",
            "usl_home/static/src/home/**/*",
            "usl_home/static/src/add_to_home/**/*",
            "usl_home/static/src/record_link/**/*",
            "usl_home/static/src/project_search/**/*",
            # The search of every view reads the grouping of a URL: its checks load with all views.
            "usl_home/static/src/url_group_by/**/*",
        ],
        # The graph and pivot views are in this bundle: a patch of them must load with it.
        "web.assets_backend_lazy": [
            "usl_home/static/src/report_link/**/*",
        ],
        "web.assets_unit_tests": [
            "usl_home/static/tests/home.test.js",
            "usl_home/static/tests/home_history.test.js",
            "usl_home/static/tests/all_activities.test.js",
            "usl_home/static/tests/record_link.test.js",
            "usl_home/static/tests/report_link.test.js",
            "usl_home/static/tests/content_search.test.js",
            "usl_home/static/tests/project_content_search.test.js",
        ],
        "web.assets_tests": [
            "usl_home/static/tests/tours/home_tours.js",
        ],
    },
    "post_init_hook": "post_init_hook",
    "installable": True,
    "application": True,
}
