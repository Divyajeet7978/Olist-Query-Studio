from __future__ import annotations

import getpass
import re
from pathlib import Path

from dotenv import set_key
from neo4j import GraphDatabase
from neo4j.exceptions import Neo4jError

PROJECT_ROOT = Path(__file__).resolve().parents[1]
READ_ONLY_USERNAME = "olist_reader"
READ_ONLY_ROLE = "olist_playground_reader"


def _cypher_string(value: str) -> str:
    if any(ord(character) < 32 for character in value):
        raise ValueError("Passwords cannot contain control characters.")
    return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"


def main() -> None:
    uri = (
        input("Neo4j Bolt URI [bolt://localhost:7687]: ").strip()
        or "bolt://localhost:7687"
    )
    database = input("Olist database name [neo4j]: ").strip() or "neo4j"
    if not re.fullmatch(r"[A-Za-z0-9_]+", database):
        raise SystemExit(
            "Database names may contain only letters, numbers, and underscores."
        )

    admin_username = input("Neo4j admin username [neo4j]: ").strip() or "neo4j"
    admin_password = getpass.getpass("Neo4j admin password (input hidden): ")
    read_password = getpass.getpass(
        f"New password for {READ_ONLY_USERNAME} (input hidden, 12+ characters): "
    )
    confirmation = getpass.getpass("Confirm new read-only password (input hidden): ")
    if len(read_password) < 12:
        raise SystemExit("The read-only password must be at least 12 characters long.")
    if read_password != confirmation:
        raise SystemExit("The read-only passwords did not match.")

    role_ref = f"`{READ_ONLY_ROLE}`"
    user_ref = f"`{READ_ONLY_USERNAME}`"
    database_ref = f"`{database}`"
    password_literal = _cypher_string(read_password)

    with GraphDatabase.driver(uri, auth=(admin_username, admin_password)) as driver:
        with driver.session(database="system") as session:
            session.run(f"CREATE ROLE {role_ref} IF NOT EXISTS").consume()
            session.run(
                f"GRANT ACCESS ON DATABASE {database_ref} TO {role_ref}"
            ).consume()
            session.run(
                f"GRANT MATCH {{*}} ON GRAPH {database_ref} NODES * TO {role_ref}"
            ).consume()
            session.run(
                f"GRANT MATCH {{*}} ON GRAPH {database_ref} "
                f"RELATIONSHIPS * TO {role_ref}"
            ).consume()
            session.run(
                f"CREATE USER {user_ref} IF NOT EXISTS "
                f"SET PASSWORD {password_literal} CHANGE NOT REQUIRED"
            ).consume()
            try:
                session.run(
                    f"ALTER USER {user_ref} SET PASSWORD {password_literal} "
                    "CHANGE NOT REQUIRED"
                ).consume()
            except Neo4jError as exc:
                if "Old password and new password cannot be the same" not in exc.message:
                    raise
                print(f"The password for {READ_ONLY_USERNAME} is already set to this value.")
            session.run(f"GRANT ROLE {role_ref} TO {user_ref}").consume()

    env_path = PROJECT_ROOT / ".env"
    settings = {
        "NEO4J_URI": uri,
        "NEO4J_DATABASE": database,
        "NEO4J_USERNAME": READ_ONLY_USERNAME,
        "NEO4J_PASSWORD": read_password,
    }
    for key, value in settings.items():
        set_key(str(env_path), key, value, quote_mode="always")

    print(f"Created/updated {READ_ONLY_USERNAME} with read-only access to {database}.")
    print(f"Saved local connection settings to {env_path}. Keep this file private.")
    print("The admin password was used only for setup and was not saved.")


if __name__ == "__main__":
    main()
