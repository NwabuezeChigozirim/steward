"""A strict reader for the small YAML subset Traefik's dynamic files use: block mappings, block lists of
scalars or mappings, plain or quoted scalars, and empty {} / []. Anything else (anchors, aliases, multi-line
strings, flow collections with content) is refused, because guessing could make an ungated route look gated."""

import re


class YamlError(Exception):
    pass


def _scalar(text: str, number: int):
    text = text.strip()
    if re.fullmatch(r"\{\s*\}", text):
        return {}
    if re.fullmatch(r"\[\s*\]", text):
        return []
    if text[:1] in "&*|>!" or text[:1] in "[{":
        raise YamlError(f"line {number}: unsupported YAML ({text[:20]})")
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "'\"":
        return text[1:-1].replace("''", "'") if text[0] == "'" else bytes(text[1:-1], "utf-8").decode("unicode_escape")
    if text in ("true", "false"):
        return text == "true"
    if re.fullmatch(r"-?\d+", text):
        return int(text)
    return text


def _strip_comment(line: str) -> str:
    quote = None
    for index, char in enumerate(line):
        if char in "'\"" and (quote is None or quote == char):
            quote = None if quote else char
        elif char == "#" and quote is None and (index == 0 or line[index - 1] in " \t"):
            return line[:index].rstrip()
    return line.rstrip()


def loads(text: str):
    lines = []
    for number, raw in enumerate(text.splitlines(), 1):
        if "\t" in raw[: len(raw) - len(raw.lstrip())]:
            raise YamlError(f"line {number}: tabs in indentation")
        line = _strip_comment(raw)
        if line.strip() and line.strip() != "---":
            lines.append((number, len(line) - len(line.lstrip()), line.strip()))
    value, index = _block(lines, 0, lines[0][1] if lines else 0)
    if index != len(lines):
        raise YamlError(f"line {lines[index][0]}: unexpected indentation")
    return value if lines else {}


def _block(lines, index, indent):
    if index >= len(lines):
        return None, index
    if lines[index][2].startswith("- ") or lines[index][2] == "-":
        return _list(lines, index, indent)
    return _mapping(lines, index, indent)


def _mapping(lines, index, indent):
    result = {}
    while index < len(lines) and lines[index][1] == indent and not lines[index][2].startswith("-"):
        number, _, text = lines[index]
        match = re.match(r"^([^:]+?|\"[^\"]*\"|'[^']*'):(\s+(.*))?$", text)
        if not match:
            raise YamlError(f"line {number}: expected 'key: value'")
        key = _scalar(match.group(1), number)
        if key in result:
            raise YamlError(f"line {number}: duplicate key {key}")
        rest = match.group(3)
        index += 1
        if rest:
            result[key] = _scalar(rest, number)
        elif index < len(lines) and lines[index][1] > indent:
            result[key], index = _block(lines, index, lines[index][1])
        elif index < len(lines) and lines[index][1] == indent and lines[index][2].startswith("- "):
            result[key], index = _list(lines, index, indent)
        else:
            result[key] = None
    return result, index


def _list(lines, index, indent):
    result = []
    while index < len(lines) and lines[index][1] == indent and lines[index][2].startswith("-"):
        number, _, text = lines[index]
        item = text[1:].strip()
        index += 1
        if not item:
            if index < len(lines) and lines[index][1] > indent:
                value, index = _block(lines, index, lines[index][1])
                result.append(value)
            else:
                result.append(None)
        elif re.match(r"^[^'\"\s][^:]*:(\s|$)", item):
            inner_indent = indent + 2
            synthetic = [(number, inner_indent, item)]
            while index < len(lines) and lines[index][1] > indent:
                synthetic.append(lines[index])
                index += 1
            value, used = _mapping(synthetic, 0, inner_indent)
            if used != len(synthetic):
                raise YamlError(f"line {synthetic[used][0]}: unexpected indentation in list item")
            result.append(value)
        else:
            result.append(_scalar(item, number))
    return result, index
