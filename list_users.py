from app import models
from app.database import session_scope

with session_scope() as db:
    users = db.query(models.User).all()
    if not users:
        print("No users found in DB!")
    for u in users:
        print(f"- {u.email} | role={u.role} | active={u.is_active} | name={u.full_name}")
