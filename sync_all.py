"""
sync_all.py (v3 - Bi-directional)
==================================
مزامنة كل جداول SQLite (ambulance.db) مع SQL Server بتاع زميلك.
بيشتغل في الاتجاهين:
  1. SQLite → SQL Server (اللي إنتي ضفتيه)
  2. SQL Server → SQLite (اللي هو ضافه)
"""
import os
from dotenv import load_dotenv          # ✨ ضيفي ده
load_dotenv()
from sqlalchemy import create_engine, text
from dbmerge import dbmerge
from datetime import datetime
import re

SQLITE_URL = os.getenv("DATABASE_URL", "sqlite:///./ambulance.db")
SQLSERVER_URL = os.getenv("SQLSERVER_URL", "")

sqlite_engine = create_engine(SQLITE_URL)
sqlserver_engine = (
    create_engine(SQLSERVER_URL, connect_args={"timeout": 5})
    if SQLSERVER_URL
    else None
)

# ترتيب الجداول (الأب قبل الابن)
TABLES_ORDER = [
    "users",
    "traffic_lights",
    "intersections",
    "roads",
    "ambulances",
    "intersection_lights",
    "signal_conflicts",
    "cameras",
    "ambulance_events",
    "emergency_operations",
    "ambulance_passages",
    "traffic_observations",
    "pedestrian_crossings",
    "pedestrian_observations",
    "traffic_signal_logs",
    "system_logs",
]

DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}[\sT]\d{2}:\d{2}:\d{2}")

def fix_date_values(row: dict) -> dict:
    for k, v in row.items():
        if isinstance(v, str) and DATE_PATTERN.match(v):
            try:
                row[k] = datetime.fromisoformat(v.replace("Z", "+00:00"))
            except ValueError:
                pass
    return row

def sync_table_to_sqlserver(table_name: str):
    """SQLite → SQL Server"""
    print(f"\n⏳ Pushing {table_name} to SQL Server...")
    
    with sqlite_engine.connect() as conn:
        result = conn.execute(text(f"SELECT * FROM {table_name}"))
        rows = result.mappings().all()
    
    if not rows:
        print(f"   ⚠️  No rows in {table_name}, skipping.")
        return
    
    data = [fix_date_values(dict(r)) for r in rows]
    key = ["intersection_id", "traffic_light_id"] if table_name == "intersection_lights" else ["id"]
    
    try:
        with dbmerge(
            engine=sqlserver_engine,
            data=data,
            table_name=table_name,
            key=key,
            schema="dbo",
        ) as merge:
            merge.exec()
        print(f"   ✅ Pushed {len(data)} rows from {table_name}")
    except Exception as e:
        print(f"   ❌ Error pushing {table_name}: {e}")


def sync_table_from_sqlserver(table_name: str):
    """SQL Server → SQLite"""
    print(f"\n⏳ Pulling {table_name} from SQL Server...")
    
    # اقرا من SQL Server
    with sqlserver_engine.connect() as conn:
        result = conn.execute(text(f"SELECT * FROM dbo.{table_name}"))
        rows = result.mappings().all()
    
    if not rows:
        print(f"   ⚠️  No rows in SQL Server's {table_name}, skipping.")
        return
    
    data = [dict(r) for r in rows]
    key = ["intersection_id", "traffic_light_id"] if table_name == "intersection_lights" else ["id"]
    
    try:
        with dbmerge(
            engine=sqlite_engine,
            data=data,
            table_name=table_name,
            key=key,
        ) as merge:
            merge.exec()
        print(f"   ✅ Pulled {len(data)} rows into {table_name}")
    except Exception as e:
        print(f"   ❌ Error pulling {table_name}: {e}")


def sync_all():
    """مزامنة كل الجداول في الاتجاهين"""
    if sqlserver_engine is None:
        raise RuntimeError(
            "SQLSERVER_URL environment variable is not set; skipping SQL Server sync."
        )
    print("🚀 Starting bi-directional sync...\n")
    
    # أولاً: ارفعي من SQLite لـ SQL Server (عشان الداتا بتاعتك تروح له)
    print("=" * 60)
    print("📤 PUSH: SQLite → SQL Server")
    print("=" * 60)
    for table in TABLES_ORDER:
        sync_table_to_sqlserver(table)
    
    # ثانياً: نزّلي من SQL Server لـ SQLite (عشان اللي هو ضافه يظهر عندك)
    print("\n" + "=" * 60)
    print("📥 PULL: SQL Server → SQLite")
    print("=" * 60)
    for table in TABLES_ORDER:
        sync_table_from_sqlserver(table)
    
    print("\n🎉 Bi-directional sync complete!")


if __name__ == "__main__":
    sync_all()