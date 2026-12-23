from app.database import SessionLocal
from app import models

db = SessionLocal()
users = db.query(models.User).all()
if not users:
    print("No users found in DB ..!")
for u in users:
    print(f"- {u.email} | role={u.role} | name={u.full_name}")