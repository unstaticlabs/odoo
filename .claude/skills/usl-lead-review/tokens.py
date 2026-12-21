"""Measure the output tokens the agents spent on a Product Feedback card.

    python3 -I tokens.py <card id>[,<card id> ...] '#<pr>' [<slug> ...]
    python3 -I tokens.py - ['=<label or phase>' ...]

tokens.md, beside this file, says what the arguments select and what to write from the
output. The script reads the workflow transcripts and the feedback burn's ledger and
writes nothing. USL_TRANSCRIPTS and USL_LEDGER point it at another tree, which is how
scripts/tests/test_skill_token_measurement.py runs this file on synthetic data.
"""
import glob, json, os, re, sys, time

card, selectors = sys.argv[1], sys.argv[2:]
wanted = set(card.split(","))  # one card, the cards of one pull request, or "-"
root = os.path.expanduser(os.environ.get(
    "USL_TRANSCRIPTS", "~/.claude/projects/-Users-valentin-Code-odoo"))
ledger = os.path.expanduser(os.environ.get(
    "USL_LEDGER", "~/.claude/scheduled-tasks/usl-monday-feedback-burn/ledger.jsonl"))
session = os.environ.get("CLAUDE_CODE_SESSION_ID")  # the conductor, for a workflow agent
keys = ("output_tokens", "input_tokens",
        "cache_creation_input_tokens", "cache_read_input_tokens")

def rows(path):  # the JSON objects of a .jsonl file; a partial last line is skipped
    for line in open(path):
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            yield row

counted = {}  # agent -> the four counts a row naming these cards already took ("-": any row)
slugs = []  # the "cluster" of every row naming one of these cards
if os.path.exists(ledger):
    for row in rows(ledger):
        cards = row.get("cards") if isinstance(row.get("cards"), list) else []
        named = bool(wanted & {str(c) for c in [row.get("card"), row.get("task"), *cards]})
        took = row.get("tokens_agents")
        if isinstance(took, dict) and (card == "-" or named):
            for agent, seen in took.items():
                counted[agent] = [max(a, b) for a, b in zip(counted.get(agent, [0] * 4), seen)]
        cluster = row.get("cluster")
        if named and isinstance(cluster, str) and cluster and cluster not in selectors + slugs:
            slugs.append(cluster)
print("selectors:", *selectors, "| from the ledger:", *(slugs or ["none"]))
selectors += slugs

agents = []  # (mtime, agent id, label, phase, transcript)
for meta in glob.glob(f"{root}/*/subagents/workflows/*/agent-*.meta.json"):
    transcript = meta[: -len(".meta.json")] + ".jsonl"
    try:
        info = json.load(open(meta))
    except (OSError, ValueError):
        continue
    if os.path.exists(transcript):
        agents.append((os.path.getmtime(transcript), os.path.basename(transcript)[6:-6],
                       info.get("description") or "", info.get("workflowPhase") or "",
                       transcript))

# "=" selects the train's shared agents of one run: the run of the newest match in this
# conductor session, which is the caller's own run when it names itself among them. An
# agent absent from that run is not taken from another one.
shared = [s[1:] for s in selectors if s.startswith("=")]
mine = [a for a in agents if session and a[4].startswith(f"{root}/{session}/")
        and (a[2] in shared or a[3] in shared)]
run = os.path.dirname(max(mine)[4]) if mine else None
chosen = {}
for s in selectors:
    if s.startswith("="):  # the newest agent of that run with this label, or of this phase
        hits = sorted(a for a in mine if os.path.dirname(a[4]) == run
                      and s[1:] in (a[2], a[3]))[-1:]
    else:  # every agent whose label names this slug, or this pull request as #<n>
        tail = r"( .*)?$" if s.startswith("#") else "$"
        hits = [a for a in agents if re.match("[a-z-]+:" + re.escape(s) + tail, a[2])]
    chosen.update((a[1], a) for a in hits)

# The script sees only the workflow transcripts (agents named <step>:<slug> or <step>:#<pr>).
# An agent the conductor launches itself is invisible to it. A card measurement that finds
# no delivery transcript ("deliver:" label) is therefore missing the build, and is partial.
partial = card != "-" and not any(a[2].startswith("deliver:") for a in chosen.values())

total, checkpoints = dict.fromkeys(keys, 0), {}
for mtime, agent, label, phase, transcript in sorted(chosen.values()):
    usage = {}  # a message is written on several lines: one usage per message id
    for record in rows(transcript):
        message = record.get("message")
        if isinstance(message, dict) and message.get("usage"):
            usage[message.get("id") or record.get("uuid")] = message["usage"]
    now = [sum(u.get(k) or 0 for u in usage.values()) for k in keys]
    before = counted.get(agent, [0] * 4)
    new = [max(0, n - b) for n, b in zip(now, before)]  # only what grew since a row took it
    print(time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(mtime)), agent, label[:44].ljust(44),
          f"{now[0]:>9,}", f"{before[0]:>9,}", f"{new[0]:>9,}")
    checkpoints[agent] = now
    total = {k: total[k] + n for k, n in zip(keys, new)}
print("columns: output now, output counted before, output added")
if partial and chosen:
    print("PARTIAL: no deliver: transcript for this card, so its build is not counted. Do not "
          "write the figure to the card; see tokens.md.")
    checkpoints = {}  # nothing is taken as counted: a later, complete measurement adds it
print(json.dumps({"tokens": total["output_tokens"] if chosen else None,
                  "tokens_source": ("partial" if partial else "measured") if chosen
                                   else "unmeasured",
                  "tokens_unit": "output", "tokens_detail": total,
                  "tokens_agents": checkpoints}))
