import sys
from app.database import SessionLocal
from app import models

def make_admin(email: str):
    db = SessionLocal()
    user = db.query(models.User).filter(models.User.email == email).first()
    if not user:
        print(f"No user with this email: {email}")
        return
    user.role = "admin"
    db.commit()
    print(f"{email} is now admin ")

if __name__ == "__main__":
    if len(sys.argv) != 2:
        print("uses: python make_admin.py admin@test.com")
    else:
        make_admin(sys.argv[1])