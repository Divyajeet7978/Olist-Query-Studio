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
