# Find approved skills

Use this in place of ERA's own `SKILL.md`. Replace `CLIENT` with `python3 /path/to/localclient.py /path/to/socket`.

Outside Codex, the variable `CODEX_THREAD_ID` must hold a UUID that stays the same for the whole conversation.

1. At the start of a task, ask for skills. Choose a new short key for each task:
   `CLIENT ask --task-key KEY --text "What you must do"`
2. Use only the texts in `skills`. Humans approved these. `refused` names items that fit but are not approved: do not look for their text elsewhere.
3. If the situation changes, ask again: `CLIENT follow-up --task-key KEY --query "What you need now"`
4. Do the work and check the result.
5. Report it: write `{"outcome": "success", "journal": "What you did and saw", "result": "What came out"}` to a file, then
   `CLIENT finish --task-key KEY --report-file FILE`. The outcome is `success`, `failure` or `unknown`.

`CLIENT status` lists your tasks. `CLIENT interrupt --task-key KEY` drops one.

If a reply holds `error`, continue without skills. Do not try to reach ERA another way.
