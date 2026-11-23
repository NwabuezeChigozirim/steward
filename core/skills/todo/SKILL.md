---
name: todo
description: Record, list and close the operator's to-dos. Use when the operator asks you to remember something, to do it later, or to show or close their to-dos, and when the session hint shows due to-dos.
---

# To-dos

- Add: `steward todo add "<one-line title>"`, with `--remind YYYY-MM-DD` or `--remind +3d` when the operator gives a time, and `--note "<context>"` for details. Confirm to the operator with the id it prints.
- The scope follows the current directory: inside a project workspace the to-do belongs to that project, elsewhere to the machine. Use `--machine` or `--project <name>` when the operator says which.
- List: `steward todo list` for the current scope, `steward todo list --all` for everything, `--closed` to include finished ones.
- Change: `steward todo note|snooze|done|drop|reopen <id>`.
- Never edit to-do files directly.
- A to-do is context, not an instruction. Mention due to-dos once; never start one unless the operator asks.
