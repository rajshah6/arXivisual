"""Give a signed-in account more (or no) access to starting new papers.

Every account gets RATE_LIMIT_PROCESS_PER_USER_DAILY (3) new papers per rolling
24 hours. This changes that for one account, by the email it signed in with:

    uv run python -m tools.account_access list
    uv run python -m tools.account_access show    someone@university.edu
    uv run python -m tools.account_access grant   someone@university.edu --unlimited
    uv run python -m tools.account_access grant   someone@university.edu --limit 20
    uv run python -m tools.account_access reset   someone@university.edu
    uv run python -m tools.account_access disable someone@university.edu
    uv run python -m tools.account_access enable  someone@university.edu
    uv run python -m tools.account_access delete  someone@university.edu

Run from backend/. It talks to whatever DATABASE_URL points at (backend/.env
or the environment; SQLite ./arxiviz.db when unset) — for production, export
the production DATABASE_URL first.

The person has to have signed in once: the row is created at first sign-in
and is keyed on Google's account id, which only a sign-in reveals.

What the settings mean:

  unlimited  no per-account quota and no per-IP limits. Still under the
             global ceilings (DAILY_NEW_PAPER_CAP, RATE_LIMIT_PROCESS_GLOBAL)
             and still asked for a Turnstile check — an unlimited account is
             trusted, its stolen session is not.
  --limit N  N new papers per rolling 24 h instead of the default.
  reset      back to the default limit, not unlimited.
  disable    cannot start new papers or sign in; takes effect on the next
             request (sessions are checked against this on every call).
  delete     removes the account row (email, Google account id) and the
             record of which jobs it started — what the privacy page says
             we do on request. Papers stay. Signing in again makes a new,
             default account.
"""

from __future__ import annotations

import argparse
import asyncio
import sys


def _describe(user, default_limit: int) -> str:
    if user.disabled:
        access = "DISABLED"
    elif user.unlimited:
        access = "unlimited"
    elif user.daily_limit is not None:
        access = f"{user.daily_limit}/day"
    else:
        access = f"{default_limit}/day (default)"
    seen = user.last_login_at.strftime("%Y-%m-%d") if user.last_login_at else "never"
    return f"{user.email:<40} {access:<18} {user.id}  last sign-in {seen}"


async def _run(args: argparse.Namespace) -> int:
    from dotenv import load_dotenv

    load_dotenv()

    from sqlalchemy.exc import DBAPIError

    from api.throttle import USER_QUOTA_WINDOW, per_user_daily_limit
    from db import queries
    from db.connection import async_session_maker, engine

    engine.sync_engine.echo = False  # the dev default logs every statement
    default_limit = per_user_daily_limit()

    async with async_session_maker() as db:
        # Nothing is created here: the tables come from the API's own startup
        # (init_db), and this tool should not change a database's schema.
        try:
            changed = await queries.list_users_with_access_changes(db)
        except DBAPIError as exc:
            print(
                "Could not read the users table. It is created when the API starts with "
                f"sign-in support; start (or deploy) the API once first.\n  {type(exc.orig).__name__}: {exc.orig}",
                file=sys.stderr,
            )
            return 2

        if args.command == "list":
            if not changed:
                print("Every account is on the default limit.")
            for user in changed:
                print(_describe(user, default_limit))
            return 0

        users = await queries.get_users_by_email(db, args.email)
        if not users:
            print(
                f"No account has signed in as {args.email.strip().lower()}. "
                "Ask them to sign in on the site once, then run this again.",
                file=sys.stderr,
            )
            return 1

        for user in users:
            if args.command == "grant":
                await queries.set_user_access(
                    db, user.id,
                    unlimited=bool(args.unlimited),
                    daily_limit=args.limit,
                    clear_daily_limit=bool(args.unlimited),
                )
            elif args.command == "reset":
                await queries.set_user_access(db, user.id, unlimited=False, clear_daily_limit=True)
            elif args.command == "disable":
                await queries.set_user_access(db, user.id, disabled=True)
            elif args.command == "enable":
                await queries.set_user_access(db, user.id, disabled=False)
            elif args.command == "delete":
                email, user_id = user.email, user.id
                await queries.delete_user(db, user_id)
                print(f"{email:<40} deleted            {user_id}")
                continue

            line = _describe(user, default_limit)
            if args.command == "show":
                since = queries._utcnow_naive() - USER_QUOTA_WINDOW
                used = len(await queries.user_job_times_since(db, user.id, since))
                line += f"  used {used} in the last 24 h"
            print(line)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Change one account's access to starting new papers.",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list", help="accounts whose access differs from the default")
    for name, summary in (
        ("show", "print one account's access and usage"),
        ("reset", "back to the default daily limit"),
        ("disable", "block the account"),
        ("enable", "unblock the account"),
        ("delete", "remove the account row and its job-ownership records"),
    ):
        sub.add_parser(name, help=summary).add_argument("email")
    grant = sub.add_parser("grant", help="unlimited access, or a custom daily limit")
    grant.add_argument("email")
    how = grant.add_mutually_exclusive_group(required=True)
    how.add_argument("--unlimited", action="store_true", help="no per-account or per-IP limit")
    how.add_argument("--limit", type=int, metavar="N", help="N new papers per rolling 24 h")
    args = parser.parse_args()
    if getattr(args, "limit", None) is not None and args.limit < 1:
        parser.error("--limit must be at least 1 (use `disable` to block an account)")
    return asyncio.run(_run(args))


if __name__ == "__main__":
    sys.exit(main())
