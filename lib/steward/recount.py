"""The recount (D110): the agent says a long instruction back in its own words, and the operator approves it
before anything changes.

This module only reads messages. hookrun keeps the state, and the guard core/guards/recount.py holds changes
back while a recount waits for the go-ahead. Optional settings, config/recount.json: {"words": 80}, the
length from which an instruction is recounted; 0 means only when the operator asks for it.
"""

import os
import re

from steward import config, paths

WORDS = 80
BRIEF_LIMIT = 6000
HEADING = "My understanding"

NOT_TYPED = re.compile(r"^\s*(<task-notification|\[SYSTEM NOTIFICATION|Another Claude session sent|<agent-message|"
                       r"<local-command|<command-name|\[Request interrupted|This session is being continued)")
WRAPPED = re.compile(r"<(system-reminder|ide_opened_file|ide_selection|tools-used-before-summary)\b[^>]*>.*?</\1>", re.S)
PASTED = re.compile(r"<pasted_content\b[^>]*>.*?</pasted_content[^>]*>|```.*?```", re.S)

ASKED = re.compile(
    r"(?i)\b(echo|recount|repeat|play back|say back|read back|tell me)\b[^.?!\n]{0,60}\bunderst(and|ood|anding)\b|"
    r"\bwait for my (approval|go)\b")
SKIP = re.compile(r"(?i)\bjust do it\b|\b(no|skip( the)?|without( a| the)?|don'?t|no need to) (recount|echo)\b")

STRONG = r"yes|yeah|yep|yup|correct|exactly|perfect|approved?|proceed|go|good|sure|that'?s (right|correct|it)"
WEAK = r"ok|okay|alright|all right|fine|great|nice|wonderful|cool"
LEAD = re.compile(rf"(?i)^\W*({STRONG})\b")
WEAK_LEAD = re.compile(rf"(?i)^\W*({WEAK})\b")
DO = (r"deploy|do|commit|push|merge|wire|install|fix|add|remove|delete|run|update|build|create|implement|complete|finish|"
      r"ship|apply|set up|write|change|make|move|start|begin|continue|go")
# "Alright, deploy it then", "Merged, wire it": a plain order is a go-ahead for what it orders.
ORDER = re.compile(rf"(?i)^\W*(({STRONG}|{WEAK}|done|merged|it'?s (done|merged)|so|then|now|please|and|you can|also|just)"
                   rf"\b[\s,.!]*)*({DO})\b")
GO = re.compile(r"(?i)\b(go ahead|proceed|carry on|get to work|you can (go|start|begin|continue|build|do it)|"
                r"let'?s (go|start|begin|do it|build)|do it|approved)\b|(^|[,.!]\s*|\band )go\s*([,.!]|$)|"
                r"^\W*(please )?(start|begin|continue|build it)\b|\byou can (deploy|push|commit|merge|install)\b")
NOT_YET = re.compile(r"(?i)\b(don'?t|do not|not yet|before you|wait|hold on|until)\b[^.!?\n]{0,40}"
                     r"\b(go|proceed|start|begin|continue|build|do it)\b")
CHANGES = re.compile(r"(?i)\bbut\b|\?|\bwait\b|\bnot\b|\badditional\b|\binstead\b|\bactually\b|\bnew update|\bone more\b")


def words_needed() -> int:
    path = paths.config_file("recount")
    value = config.read_optional(path, {"words"}).get("words", WORDS)
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else WORDS


def off() -> bool:
    """No operator answers a review run or a one-shot `claude -p`, so nothing may wait for one there."""
    chosen = os.environ.get("STEWARD_RECOUNT")
    if os.environ.get("STEWARD_REVIEW") or chosen == "off":
        return True
    return chosen != "on" and os.environ.get("CLAUDE_CODE_ENTRYPOINT") == "sdk-cli"


def typed(text: str) -> str:
    """What the operator wrote: no pasted material, reminders, notifications or slash commands."""
    text = WRAPPED.sub(" ", text or "").strip()
    if NOT_TYPED.match(text) or re.match(r"/[a-z][\w:-]*(\s|$)", text):
        return ""
    return PASTED.sub(" ", text).strip()


def approves(text: str) -> bool:
    """True when a reply to a recount is a go-ahead rather than a correction or a question."""
    if NOT_YET.search(text):
        return False
    if GO.search(text[:300]):
        return True
    if CHANGES.search(text):
        return False
    return bool(LEAD.match(text) or ORDER.match(text)) or (bool(WEAK_LEAD.match(text)) and len(text.split()) <= 8)


def read(text: str, waiting: bool, limit: int) -> str:
    """What an operator's message means for the recount: start, skip, approved, waiting or nothing ('')."""
    if SKIP.search(text):
        return "skip"
    if ASKED.search(text) or (limit and len(text.split()) >= limit):
        return "start"
    if waiting:
        return "approved" if approves(text) else "waiting"
    return ""


def brief(message: str) -> str:
    """The recount inside an agent's message, from its heading on; '' when the message holds none."""
    match = re.search(r"(?im)^.*\b(my )?understanding\b.*$", message or "")
    return message[match.start():].strip()[:BRIEF_LIMIT] if match else ""


START = f"""Steward: the operator wants to check your understanding of this instruction before you change anything.
If it asks for work: look at whatever you need first (reading is open), then reply with a short recount under the
heading "{HEADING}" and stop. Use your own words, not theirs, and keep it well shorter than their message:
- what they want, as a short list, with the reason when they gave one
- what you will do, and what you will leave alone
- what you assumed where they were vague, and anything you need them to answer
End by asking for the go-ahead. Changes stay blocked until they reply.
If it only asks a question or tells you something, answer normally; no recount is needed."""

WAITING = f"""Steward: your recount is still waiting for the operator's go-ahead, and this message does not clearly give
it. Answer it or take the correction in, then recount only what changed under the heading "{HEADING}" and
ask for the go-ahead again. If they did mean go ahead, ask them to reply "go"."""

APPROVED = """Steward: the operator approved your recount; go ahead. Anything they added in this message is part of it.
Before you report that you are finished, check the work against each point of the recount and say how each one
ended, including any you did not do."""

AGREED = """Steward: earlier in this session the operator approved this recount. It is still what they agreed to, unless
they have said otherwise since:

"""
