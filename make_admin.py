import sys
from app import models
from app.database import session_scope


def make_admin(email: str) -> None:
    normalized = email.strip().lower()
    with session_scope() as db:
        user = db.query(models.User).filter(models.User.email == normalized).first()
        if not user:
            print(f"No user with this email: {normalized}")
            return
        user.role = "admin"
        print(f"{normalized} is now admin")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print("Usage: python make_admin.py admin@test.com")
    else:
        make_admin(sys.argv[1])
