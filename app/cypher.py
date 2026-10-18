from __future__ import annotations

import re


class CypherValidationError(ValueError):
    pass


_DISALLOWED = {
    "ALTER",
    "APOC",
    "CALL",
    "CREATE",
    "DBMS",
    "DENY",
    "DELETE",
    "DETACH",
    "DROP",
    "FOREACH",
    "GRANT",
    "GDS",
    "LOAD",
    "MERGE",
    "REMOVE",
    "REVOKE",
    "SET",
    "SHOW",
    "TERMINATE",
    "TRANSACTION",
    "USE",
}
_STRING_LITERAL = re.compile(r"""'(?:\\.|''|[^'\\])*'|"(?:\\.|""|[^"\\])*" """.strip())
_TOKEN = re.compile(r"[A-Za-z_][A-Za-z_0-9]*")
_NODE_BINDING = re.compile(r"\(\s*([A-Za-z_]\w*)\s*:\s*([A-Za-z_]\w*)")
_PROPERTY_ACCESS = re.compile(r"(?<![\w.])([A-Za-z_]\w*)\.([A-Za-z_]\w*)")


_MAP_LITERAL = re.compile(r"\{[^{}]*\}")
_NODE = r"\(\s*([A-Za-z_]\w*)?\s*(?::\s*([A-Za-z_]\w*))?\s*\)"
_RELATIONSHIP_STEP = re.compile(
    _NODE
    + r"\s*(<)?-\[\s*(?:[A-Za-z_]\w*)?\s*:\s*([A-Za-z_]\w*)\s*\]-(>)?\s*(?="
    + _NODE
    + ")"
)


def _labels_by_variable(code: str) -> dict[str, str]:
    labels: dict[str, set[str]] = {}
    for variable, label in _NODE_BINDING.findall(code):
        labels.setdefault(variable, set()).add(label)
    # Variables reused with different labels, such as in separate UNION
    # branches, are left out rather than guessed.
    return {variable: next(iter(found)) for variable, found in labels.items() if len(found) == 1}


def find_label_property_mismatches(
    query: str, label_properties: dict[str, set[str]]
) -> list[str]:
    code = _STRING_LITERAL.sub("''", query)
    labels_by_variable = _labels_by_variable(code)

    problems: list[str] = []
    for variable, prop in dict.fromkeys(_PROPERTY_ACCESS.findall(code)):
        # Unbound names are functions or aliases.
        label = labels_by_variable.get(variable)
        if label is None:
            continue
        if label not in label_properties or prop in label_properties[label]:
            continue
        owners = sorted(name for name, props in label_properties.items() if prop in props)
        hint = f" (it exists on {', '.join(owners)})" if owners else ""
        problems.append(f"{label} has no property {prop}{hint}.")
    return problems


def validate_read_query(query: str) -> str:
    normalized = query.strip()
    if not normalized:
        raise CypherValidationError("The Cypher query is empty.")
    if len(normalized) > 10_000:
        raise CypherValidationError("The Cypher query exceeds 10,000 characters.")
    code = _STRING_LITERAL.sub("''", normalized)
    if any(marker in code for marker in (";", "//", "/*", "*/", "`")):
        raise CypherValidationError(
            "Semicolons, comments, and escaped identifiers are not allowed."
        )

    tokens = [match.group(0).upper() for match in _TOKEN.finditer(code)]
    starts_with_match = tokens and tokens[0] == "MATCH"
    starts_with_optional_match = tokens[:2] == ["OPTIONAL", "MATCH"]
    if not starts_with_match and not starts_with_optional_match:
        raise CypherValidationError("Queries must begin with MATCH or OPTIONAL MATCH.")

    disallowed = sorted(set(tokens) & _DISALLOWED)
    if disallowed:
        raise CypherValidationError(
            f"Disallowed Cypher operation(s): {', '.join(disallowed)}."
        )
    return normalized


def find_relationship_direction_mismatches(
    query: str, relationships: set[tuple[str, str, str]]
) -> list[str]:
    code = _MAP_LITERAL.sub("", _STRING_LITERAL.sub("''", query))
    labels_by_variable = _labels_by_variable(code)
    known_types = {rel_type for _, rel_type, _ in relationships}

    problems: list[str] = []
    for step in _RELATIONSHIP_STEP.finditer(code):
        left_var, left_label, incoming, rel_type, outgoing, right_var, right_label = (
            step.groups()
        )
        left = left_label or labels_by_variable.get(left_var or "")
        right = right_label or labels_by_variable.get(right_var or "")
        # Undirected steps, unknown endpoints, and unknown types are left to
        # Neo4j and the EXPLAIN check.
        if bool(incoming) == bool(outgoing) or not left or not right:
            continue
        if rel_type not in known_types:
            continue
        start, end = (left, right) if outgoing else (right, left)
        if (start, rel_type, end) in relationships:
            continue
        if (end, rel_type, start) in relationships:
            problems.append(f"{rel_type} goes from {end} to {start}, not from {start} to {end}.")
        else:
            problems.append(f"{rel_type} does not connect {start} to {end}.")
    return list(dict.fromkeys(problems))
