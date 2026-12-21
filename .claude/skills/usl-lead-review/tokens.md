# Measuring the tokens spent on a card

`usl_feedback_tokens` holds **output tokens, measured from the agents' transcripts**.
No agent of the feedback burn sees a harness count: all nine lead reviews of 2026-12-09
and 2026-12-21 recorded in the ledger that the harness gave none. The transcripts
record the usage of every model call, so the lead and the merge train measure them.

## The unit

Output tokens: the `output_tokens` of every call, summed. The burn's budget counts the
same unit (`budget.spent()` in `workflow.mjs`). The other three counts measure how much
context an agent re-read, not the work it produced: on 2026-12-21 the run's agents wrote
1.30 M output tokens and read 301 M from cache. The ledger row keeps all four.

## Where the transcripts are

Each launch of a workflow writes one folder:

```
~/.claude/projects/-Users-valentin-Code-odoo/<conductor session>/subagents/workflows/<run>/
  agent-<id>.jsonl        one agent's transcript
  agent-<id>.meta.json    its label ("description") and phase ("workflowPhase")
```

`-Users-valentin-Code-odoo` is the conductor's checkout, `/Users/valentin/Code/odoo`,
with each `/` turned into `-`. Search only that folder: other projects run workflows
too, and their `fix:#12` is not ours.

The burn names an agent after the card's work: `deliver:<slug>`, `review:<slug>` (the
lead) and `fresh-review:<slug>` for a delivery; `fix:#<pr>`, `fresh-review:#<pr>` and
`fresh-review:#<pr> after fix` in the merge train. `queue` and `land queue` work for the
whole merge-train batch, and so does the Land phase's agent, which has no label.

## Measure

Claude Code writes one message on several lines that repeat its `message.id` and its
usage, so the script counts each id once: one review transcript had 91 usage lines for
49 messages. It also skips every agent a ledger row already lists in `tokens_agents` for
the card, so a transcript is counted once, whoever measures it and in whatever run.

```bash
python3 -I - <card id> <slug> '#<pr>' <<'EOF'
import glob, json, os, re, sys, time

card, selectors = sys.argv[1], sys.argv[2:]
root = os.path.expanduser(os.environ.get(
    "USL_TRANSCRIPTS", "~/.claude/projects/-Users-valentin-Code-odoo"))
ledger = os.path.expanduser(os.environ.get(
    "USL_LEDGER", "~/.claude/scheduled-tasks/usl-monday-feedback-burn/ledger.jsonl"))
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

counted = set()  # agents a ledger row already counted for this card
if card != "-" and os.path.exists(ledger):
    for row in rows(ledger):
        cards = row.get("cards") if isinstance(row.get("cards"), list) else []
        if card in {str(c) for c in [row.get("card"), row.get("task"), *cards]}:
            counted.update(row.get("tokens_agents") or [])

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

chosen = {}
for s in selectors:
    if s.startswith("="):  # the newest agent with this label, or of this phase
        hits = sorted(a for a in agents if s[1:] in (a[2], a[3]))[-1:]
    else:  # every agent whose label names this slug, or this pull request as #<n>
        tail = r"( .*)?$" if s.startswith("#") else "$"
        hits = [a for a in agents if re.match("[a-z-]+:" + re.escape(s) + tail, a[2])]
    chosen.update((a[1], a) for a in hits)

total, new = dict.fromkeys(keys, 0), []
for mtime, agent, label, phase, transcript in sorted(chosen.values()):
    usage = {}  # a message is written on several lines: one usage per message id
    for record in rows(transcript):
        message = record.get("message")
        if isinstance(message, dict) and message.get("usage"):
            usage[message.get("id") or record.get("uuid")] = message["usage"]
    sums = {k: sum(u.get(k) or 0 for u in usage.values()) for k in keys}
    print(time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(mtime)), agent, label[:44].ljust(44),
          *(f"{sums[k]:>11,}" for k in keys), "counted before" if agent in counted else "")
    if agent not in counted:
        new.append(agent)
        total = {k: total[k] + sums[k] for k in keys}
print("columns: output, input, cache creation, cache read")
print(json.dumps({"tokens": total["output_tokens"] if chosen else None,
                  "tokens_source": "measured" if chosen else "unmeasured",
                  "tokens_unit": "output", "tokens_detail": total, "tokens_agents": new}))
EOF
```

- `<slug>`: every transcript, in any run, labelled `<step>:<slug>`.
- `#<pr>`: every transcript labelled `<step>:#<pr>`, with or without a suffix. It means
  a pull request on `unstaticlabs/odoo`; for a card whose pull request is on another
  repository, pass the slug alone.
- `=<label or phase>`: the newest transcript with that label or of that phase, such as
  `=queue`, `=land queue` or `=Land`. Use it for agents of the run you are in.
- `-` as the card id measures without skipping anything the ledger counted.

It prints one line per transcript, oldest first: time, agent, label, the four counts,
and "counted before" when the ledger already holds it. Then it prints the token fields
of the ledger row. Read the lines before you write: drop a transcript of another card
that reused the slug. Your own transcript counts up to the moment you run the script,
so run it last, just before the write.

## Write it down

- **The card:** add `tokens` to `usl_feedback_tokens`, in the same write as `stage_id`
  and `state`. The first measured write on a card, while no ledger row for it says
  `"tokens_source": "measured"`, **replaces** the field instead of adding to it: the
  value already there is an estimate or a harness total in another unit. Card 3860 held
  90,000 from 2026-12-09 (a 60,000 self-report plus about 30,000 guessed); the same pass
  measures 20,453.
- **Several cards on one cluster or pull request:** measure once, with any of them,
  add an even share to each, and name them all in the ledger row's `cards`.
  Measuring once per card would count the same transcripts on every card.
- **The chatter note:** the figure, "output tokens", the agents it covers, and the old
  value when the write replaced one.
- **The ledger row:** `tokens`, `tokens_source`, `tokens_unit`, `tokens_detail` and
  `tokens_agents` as printed, plus `tokens_replaced` with the old value when there was
  one.

**When nothing is found** (another tool, a session outside the burn, a changed layout),
the script prints `"tokens": null` and `"tokens_source": "unmeasured"`. Leave
`usl_feedback_tokens` unchanged, write "unmeasured" in the chatter note, and append the
ledger row as printed. Never write an estimate into the field.
