"""The real live service for the editor's tests, with passes named after people."""

import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "../../../services/usl-knowledge-live"))
os.environ.setdefault("USL_KNOWLEDGE_ODOO_URL", "http://odoo.test")

import app  # noqa: E402
import rooms  # noqa: E402
import uvicorn  # noqa: E402

rooms.SAVE_IDLE, rooms.SAVE_MAX = 0.05, 0.2
app.ASK_AGAIN = 0.5


def ask_odoo(token):
    # A pass cannot hold a slash.
    person, _, path = token.replace("~", "/").partition(".")
    if person == "move":
        source, target = path.split(">")
        return {"aud": "move", "from": source, "to": target, "exp": time.time() + 900}
    if os.path.exists(os.path.join(os.environ["USL_KNOWLEDGE_STATE"], f"without-{person}")):
        return None
    return {"aud": "canvas", "path": path if path.endswith(".md") else f"{path}.canvas", "name": person, "login": person, "write": person != "reader", "exp": time.time() + 900}


app._ask_odoo = ask_odoo
# The process that opens the images reads this file again.
if __name__ == "__main__":
    uvicorn.run(app.app, port=int(sys.argv[1]), log_level="error", ws="websockets")
