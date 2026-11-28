"""Give every DEMO user one walkthrough password, without the first-sign-in change (local walkthroughs only).

Refuses unless SCOS_ALLOW_DEMO_PASSWORDS=1, and touches only the fictional demo accounts in seed/demo_seed.py.
Never run it against a database with real users.

    SCOS_ALLOW_DEMO_PASSWORDS=1 SCOS_DEMO_PASSWORD=<at least 12 characters> python -m seed.set_demo_passwords
"""
import os
import sys

from sqlalchemy import select

from app import auth, config
from app.main import create_app
from seed.demo_seed import USERS


def main() -> int:
    if os.environ.get("SCOS_ALLOW_DEMO_PASSWORDS") != "1":
        print("Refused: set SCOS_ALLOW_DEMO_PASSWORDS=1 to confirm this is a local demo database.")
        return 2
    pw = os.environ.get("SCOS_DEMO_PASSWORD", "")
    if len(pw) < 12:
        print("Refused: SCOS_DEMO_PASSWORD must be at least 12 characters.")
        return 2
    create_app(config.DATABASE_URL)
    from app.db import SessionLocal
    from app.models import User
    names = {u[0] for u in USERS}
    h = auth.hash_password(pw)
    with SessionLocal() as db:
        users = list(db.scalars(select(User).where(User.username.in_(names))))
        for u in users:
            u.password_hash, u.must_change_password = h, False
        db.commit()
    print(f"Walkthrough password set for {len(users)} demo users.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
