import re

NAME = "decision-format"
SUMMARY = "Questions to the operator offer real options with pros, cons and undo"
KINDS = {"question"}

UNDO = re.compile(r"Undo:\s*(easy|hard)\b", re.I)
FORMAT = ("Ask one to four questions, each with two to four real options. Put a recommended option first with "
          "\"(Recommended)\" and its reason. Every option states \"PRO: ... CON: ... Undo: easy\" or \"Undo: hard\". "
          "Clarifying what the operator meant can be asked as plain text instead.")


def option_text(option) -> str:
    if isinstance(option, dict):
        return " ".join(str(option.get(k, "")) for k in ("label", "description"))
    return str(option)


def check(event):
    questions = event.tool_input.get("questions")
    if not isinstance(questions, list) or not questions:
        return None
    problems = []
    if len(questions) > 4:
        problems.append(f"{len(questions)} questions at once")
    for number, question in enumerate(questions, 1):
        options = question.get("options") if isinstance(question, dict) else None
        if not isinstance(options, list):
            continue
        if not 2 <= len(options) <= 4:
            problems.append(f"question {number} has {len(options)} options")
        for position, option in enumerate(options, 1):
            text = option_text(option)
            missing = [m for m, ok in (("PRO:", "PRO:" in text), ("CON:", "CON:" in text),
                                       ("Undo:", bool(UNDO.search(text)))) if not ok]
            if missing:
                problems.append(f"question {number} option {position} lacks {', '.join(missing)}")
            if "(Recommended)" in text and position != 1:
                problems.append(f"question {number}: the recommended option must come first")
    if problems:
        return "This question does not follow the decision format (" + "; ".join(problems[:5]) + "). " + FORMAT
    return None
