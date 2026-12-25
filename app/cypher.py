from __future__ import annotations

import re
from collections.abc import Collection, Mapping
from typing import Any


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
_RELATIONSHIP_BINDING = re.compile(r"\[\s*([A-Za-z_]\w*)\s*:\s*([A-Za-z_]\w*)\s*\]")
_NULL_COMPARISON = re.compile(r"(?:=|<>)\s*null\b", re.IGNORECASE)
_INLINE_NULL = re.compile(r":\s*null\s*(?=,|$)", re.IGNORECASE)
_PROPERTY_ACCESS = re.compile(r"(?<![\w.])([A-Za-z_]\w*)\.([A-Za-z_]\w*)")

_DATE_FUNCTION = re.compile(
    r"(?<![\w.])(year|quarter|month)\s*\(\s*([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)?)\s*\)",
    re.IGNORECASE,
)
_AVERAGE_ALIAS = re.compile(r"\bAS\s+(\w*(?:avg|average)\w*)", re.IGNORECASE)
# Any division except the "/ 100" that rounds to two decimals.
_DIVISION = re.compile(r"/(?!\s*100(?:\.0)?(?![\w.]))")

_MAP_LITERAL = re.compile(r"\{[^{}]*\}")
_NODE = r"\(\s*([A-Za-z_]\w*)?\s*(?::\s*([A-Za-z_]\w*))?\s*\)"
_RELATIONSHIP_STEP = re.compile(
    _NODE
    + r"\s*(<)?-\[\s*(?:[A-Za-z_]\w*)?\s*:\s*([A-Za-z_]\w*)\s*\]-(>)?\s*(?="
    + _NODE
    + ")"
)
_INLINE_FILTER = re.compile(
    r"\(\s*(?:[A-Za-z_]\w*)?\s*:\s*([A-Za-z_]\w*)\s*\{([^{}]*)\}"
)
_INLINE_KEY = re.compile(r"(?:^|,)\s*([A-Za-z_]\w*)\s*:")
# String literals are replaced with '<index>' before these patterns are applied.
_VALUE = r"'\d+'|\$\w+"
_INLINE_VALUE = re.compile(rf"(?:^|,)\s*([A-Za-z_]\w*)\s*:\s*({_VALUE})\s*(?=,|$)")
_EQUALITY = re.compile(
    r"(?<![\w.])([A-Za-z_]\w*)\.([A-Za-z_]\w*)\s*"
    rf"(?:=\s*({_VALUE})|IN\s*\[([^\[\]]*)\])",
    re.IGNORECASE,
)
_NON_DATETIME_COMPARISON = re.compile(
    r"(?<![\w.])([A-Za-z_]\w*)\.([A-Za-z_]\w*)\s*(?:<>|<=|>=|=|<|>)\s*"
    rf"({_VALUE}|(?:date|localdatetime)\s*\()",
    re.IGNORECASE,
)


def _labels_by_variable(code: str) -> dict[str, str]:
    labels: dict[str, set[str]] = {}
    for variable, label in _NODE_BINDING.findall(code):
        labels.setdefault(variable, set()).add(label)
    # Variables reused with different labels, such as in separate UNION
    # branches, are left out rather than guessed.
    return {variable: next(iter(found)) for variable, found in labels.items() if len(found) == 1}


def find_label_property_mismatches(
    query: str, label_properties: Mapping[str, Collection[str]]
) -> list[str]:
    code = _STRING_LITERAL.sub("''", query)
    labels_by_variable = _labels_by_variable(code) | dict(
        _RELATIONSHIP_BINDING.findall(code)
    )

    # Unbound names are functions or aliases.
    reads = [
        (labels_by_variable[variable], prop)
        for variable, prop in _PROPERTY_ACCESS.findall(code)
        if variable in labels_by_variable
    ]
    for label, body in _INLINE_FILTER.findall(code):
        reads.extend((label, prop) for prop in _INLINE_KEY.findall(body))

    problems: list[str] = []
    for label, prop in dict.fromkeys(reads):
        if label not in label_properties or prop in label_properties[label]:
            continue
        owners = sorted(name for name, props in label_properties.items() if prop in props)
        hint = f" (it exists on {', '.join(owners)})" if owners else ""
        problems.append(f"{label} has no property {prop}{hint}.")
    return problems


def _index_strings(query: str) -> tuple[str, list[str]]:
    strings: list[str] = []

    def replace(match: re.Match[str]) -> str:
        strings.append(match.group(0)[1:-1])
        return f"'{len(strings) - 1}'"

    return _STRING_LITERAL.sub(replace, query), strings


def find_value_filters(
    query: str, parameters: Mapping[str, Any]
) -> list[tuple[str, str, Any]]:
    """Find the literal values a query requires a node property to equal.

    Parameters
    ----------
    query : str
        The Cypher query.
    parameters : Mapping[str, Any]
        Query parameters, used to resolve ``$name`` references.

    Returns
    -------
    list[tuple[str, str, Any]]
        Label, property, and value of each string or parameter filter.
    """
    code, strings = _index_strings(query)
    labels_by_variable = _labels_by_variable(code)

    found: list[tuple[str, str, str]] = []
    for label, body in _INLINE_FILTER.findall(code):
        found.extend((label, prop, token) for prop, token in _INLINE_VALUE.findall(body))
    for variable, prop, token, items in _EQUALITY.findall(code):
        if label := labels_by_variable.get(variable):
            tokens = [token] if token else re.findall(_VALUE, items)
            found.extend((label, prop, item) for item in tokens)

    filters = []
    for label, prop, token in dict.fromkeys(found):
        value = parameters.get(token[1:]) if token[0] == "$" else strings[int(token[1:-1])]
        if value is not None:
            filters.append((label, prop, value))
    return filters


def find_datetime_type_mismatches(
    query: str,
    parameters: Mapping[str, Any],
    datetime_properties: Collection[tuple[str, str]],
) -> list[str]:
    """Find datetime properties compared with a value of another type.

    Cypher evaluates such a comparison to null, so the filter matches nothing.

    Parameters
    ----------
    query : str
        The Cypher query.
    parameters : Mapping[str, Any]
        Query parameters, used to skip references that are not supplied.
    datetime_properties : Collection[tuple[str, str]]
        Label and name of every property that stores a datetime.

    Returns
    -------
    list[str]
        One problem description per property.
    """
    code, _ = _index_strings(query)
    labels_by_variable = _labels_by_variable(code)
    problems = [
        f"{variable}.{prop} is a datetime and never matches a string, date(), or "
        "localdatetime(); compare it with datetime('YYYY-MM-DDT00:00:00')."
        for variable, prop, value in _NON_DATETIME_COMPARISON.findall(code)
        if (labels_by_variable.get(variable), prop) in datetime_properties
        and (value[0] != "$" or value[1:] in parameters)
    ]
    return list(dict.fromkeys(problems))


def replace_filter_value(query: str, old: str, new: str) -> str:
    """Replace every string literal equal to ``old`` with ``new``.

    Parameters
    ----------
    query : str
        The Cypher query.
    old : str
        Literal text to replace, without quotes.
    new : str
        Replacement text, without quotes.

    Returns
    -------
    str
        The query with the literals replaced.
    """
    escaped = new.replace("\\", "\\\\").replace("'", "\\'")
    return _STRING_LITERAL.sub(
        lambda match: f"'{escaped}'" if match.group(0)[1:-1] == old else match.group(0),
        query,
    )


def finish_with_return(query: str) -> str:
    """Turn a final ``WITH`` into the ``RETURN`` that the query is missing.

    Parameters
    ----------
    query : str
        The Cypher query.

    Returns
    -------
    str
        The completed query, or the same query if it already returns or its last
        ``WITH`` has a ``WHERE``, which ``RETURN`` cannot take.
    """
    # Blank out strings without moving the remaining text.
    code = _STRING_LITERAL.sub(lambda match: " " * len(match.group(0)), query)
    clauses = list(re.finditer(r"(?<!STARTS )(?<!ENDS )\bWITH\b|\bRETURN\b", code, re.IGNORECASE))
    if not clauses or clauses[-1].group(0).upper() == "RETURN":
        return query
    start, end = clauses[-1].span()
    if re.search(r"\b(?:WHERE|MATCH)\b", code[end:], re.IGNORECASE):
        return query
    return f"{query[:start]}RETURN{query[end:]}"


def use_temporal_accessors(query: str) -> str:
    """Rewrite SQL date functions such as ``year(x)`` as ``x.year``.

    Parameters
    ----------
    query : str
        The Cypher query.

    Returns
    -------
    str
        The query with ``year``, ``quarter`` and ``month`` calls replaced.
    """
    # Blank out strings without moving the remaining text.
    code = _STRING_LITERAL.sub(lambda match: " " * len(match.group(0)), query)
    for match in reversed(list(_DATE_FUNCTION.finditer(code))):
        accessor = f"{match.group(2)}.{match.group(1).lower()}"
        query = query[: match.start()] + accessor + query[match.end() :]
    return query


def find_mislabelled_averages(query: str) -> list[str]:
    """Find columns named as an average in a query that only sums.

    Parameters
    ----------
    query : str
        The Cypher query.

    Returns
    -------
    list[str]
        One message per mislabelled column.
    """
    code = _STRING_LITERAL.sub("''", query)
    if (
        not re.search(r"\bsum\s*\(", code, re.IGNORECASE)
        or re.search(r"\bavg\s*\(", code, re.IGNORECASE)
        or _DIVISION.search(code)
    ):
        return []
    return [
        f"Column {alias} is named as an average but the query only sums; "
        "use avg(...) for an average."
        for alias in dict.fromkeys(_AVERAGE_ALIAS.findall(code))
    ]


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
    if "HAVING" in tokens or re.search(r"\bGROUP\s+BY\b", code, re.IGNORECASE):
        raise CypherValidationError(
            "Cypher has no GROUP BY or HAVING. Group in WITH and filter with WHERE: "
            "WITH <group key> AS key, count(x) AS total WHERE total > 2 "
            "RETURN count(key) AS groups."
        )
    if _NULL_COMPARISON.search(code) or any(
        _INLINE_NULL.search(body) for _, body in _INLINE_FILTER.findall(code)
    ):
        raise CypherValidationError(
            "Comparing with null never matches. Use IS NULL for a missing value or "
            "IS NOT NULL for a recorded one."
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


def correct_relationship_directions(
    query: str, relationships: set[tuple[str, str, str]]
) -> str:
    """Reverse arrows that are only valid in the opposite direction.

    Parameters
    ----------
    query : str
        The Cypher query.
    relationships : set[tuple[str, str, str]]
        Start label, type, and end label of every relationship in the graph.

    Returns
    -------
    str
        The query with each unambiguous wrong direction corrected.
    """
    # Blank out strings and maps without moving the remaining text.
    code = _STRING_LITERAL.sub(lambda match: "'" + "x" * (len(match.group(0)) - 2) + "'", query)
    code = _MAP_LITERAL.sub(lambda match: " " * len(match.group(0)), code)
    labels_by_variable = _labels_by_variable(code)

    corrected = query
    for step in reversed(list(_RELATIONSHIP_STEP.finditer(code))):
        left_var, left_label, incoming, rel_type, outgoing, right_var, right_label = (
            step.groups()
        )
        left = left_label or labels_by_variable.get(left_var or "")
        right = right_label or labels_by_variable.get(right_var or "")
        if bool(incoming) == bool(outgoing) or not left or not right:
            continue
        start, end = (left, right) if outgoing else (right, left)
        if (start, rel_type, end) in relationships or (end, rel_type, start) not in relationships:
            continue
        arrow_start = code.index("-", step.end(2) if left_label else step.start())
        arrow_end = code.index("]-", step.end(4)) + 2
        if outgoing:
            arrow = "<" + corrected[arrow_start : arrow_end]
            arrow_end += 1
        else:
            arrow_start = step.start(3)
            arrow = corrected[arrow_start + 1 : arrow_end] + ">"
        corrected = corrected[:arrow_start] + arrow + corrected[arrow_end:]
    return corrected
