"""Provision and revoke operator credentials from the trusted application host."""

import argparse
import re

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from etl_workbench import models as m
from etl_workbench.auth import issue_token, token_digest
from etl_workbench.database import build_engine, database_url

USERNAME = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")


def provision(db: Session, username: str, roles: list[str]) -> str:
    if USERNAME.fullmatch(username) is None:
        raise ValueError("Use 1–64 lowercase letters, numbers, dots, underscores, or hyphens.")
    selected = sorted({m.OperatorRole(role).value for role in roles})
    token = issue_token()
    db.add(m.OperatorAccount(username=username, roles=selected, token_sha256=token_digest(token)))
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise ValueError("That operator name already exists.") from exc
    return token


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("create")
    create.add_argument("username")
    create.add_argument(
        "--role", choices=[role.value for role in m.OperatorRole], action="append", required=True
    )
    for command in ("rotate", "disable"):
        commands.add_parser(command).add_argument("username")
    args = parser.parse_args()

    engine = build_engine(database_url())
    try:
        with Session(engine) as db:
            if args.command == "create":
                print(provision(db, args.username, args.role))
                return 0
            account = db.scalar(
                select(m.OperatorAccount).where(m.OperatorAccount.username == args.username)
            )
            if account is None:
                raise ValueError("Operator not found.")
            db.execute(delete(m.OperatorSession).where(m.OperatorSession.account_id == account.id))
            if args.command == "disable":
                account.enabled = False
                db.commit()
                print("Operator disabled.")
            else:
                if not account.enabled:
                    raise ValueError("Choose an enabled operator to rotate its token.")
                token = issue_token()
                account.token_sha256 = token_digest(token)
                db.commit()
                print(token)
            return 0
    except ValueError as exc:
        parser.exit(1, f"{exc}\n")
    finally:
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
