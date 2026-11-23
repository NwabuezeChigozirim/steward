---
name: steward
description: How to work on a machine run by Steward. Use at the start of any task that touches the machine, its services, tools or settings, and whenever you are about to work something out by hand.
---

# Working on a Steward machine

1. Run `steward help` to see every command and check on this machine. If a command exists for the task, use it instead of doing the work by hand.
2. Run `steward status` for facts about the machine. Do not rely on a stored description of live state.
3. Run `steward doctor` before and after a change to shared infrastructure. Every finding names its fix.
4. When a guard blocks you, read its message: it names the right way. Never work around it.
5. When you do something by hand that has been done before, propose a command with `steward new command`.
6. Report what changed, what you verified, what you did not verify, and what is uncertain.
