import pyodbc
from app.database import SessionLocal
from app import models

# بيانات زميلك
SQLSERVER_IP = "100.108.156.7"
DB_NAME = "Smart_Traffic_Analytics"
DB_USER = "remote_user"
DB_PASS = "Kalma1-Kalma2-Kalma3-47!"

def get_sqlserver_connection():
    conn_str = (
        f"DRIVER={{ODBC Driver 18 for SQL Server}};"
        f"SERVER={SQLSERVER_IP},1433;"
        f"DATABASE={DB_NAME};"
        f"UID={DB_USER};"
        f"PWD={DB_PASS};"
        "TrustServerCertificate=yes;"
        "Connection Timeout=5;"
    )
    return pyodbc.connect(conn_str)

def sync_data():
    # 1. الاتصال بـ SQL Server
    conn = get_sqlserver_connection()
    
    # 2. قراءة الداتا من SQLite
    db = SessionLocal()
    lights = db.query(models.TrafficLight).all()
    ambs = db.query(models.Ambulance).all()
    events = db.query(models.AmbulanceEvent).all()
    db.close()

    cursor = conn.cursor()

    # 3. مزامنة الإشارات
    for l in lights:
        cursor.execute("""
            MERGE INTO TrafficLights AS target
            USING (SELECT ? AS id) AS source
            ON (target.id = source.id)
            WHEN MATCHED THEN 
                UPDATE SET name=?, latitude=?, longitude=?, current_state=?, green_seconds=?, congestion_level=?, is_emergency_override=?
            WHEN NOT MATCHED THEN 
                INSERT (id, name, latitude, longitude, current_state, green_seconds, congestion_level, is_emergency_override, updated_at) 
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, GETDATE());
        """, l.id,
             l.name, l.latitude, l.longitude, l.current_state, l.current_green_seconds, l.congestion_level, l.is_emergency_override,
             l.id, l.name, l.latitude, l.longitude, l.current_state, l.current_green_seconds, l.congestion_level, l.is_emergency_override)

    # 4. مزامنة الإسعافات
    for a in ambs:
        cursor.execute("""
            MERGE INTO Ambulances AS target
            USING (SELECT ? AS id) AS source
            ON (target.id = source.id)
            WHEN MATCHED THEN 
                UPDATE SET tracker_id=?, latitude=?, longitude=?, status=?, speed_kmh=?, heading=?
            WHEN NOT MATCHED THEN 
                INSERT (id, tracker_id, latitude, longitude, status, speed_kmh, heading, last_seen) 
                VALUES (?, ?, ?, ?, ?, ?, ?, GETDATE());
        """, a.id,
             a.tracker_id, a.latitude, a.longitude, a.status, a.speed_kmh, a.heading,
             a.id, a.tracker_id, a.latitude, a.longitude, a.status, a.speed_kmh, a.heading)

    # 5. مزامنة الأحداث
    for e in events:
        cursor.execute("""
            MERGE INTO AmbulanceEvents AS target
            USING (SELECT ? AS id) AS source
            ON (target.id = source.id)
            WHEN NOT MATCHED THEN 
                INSERT (id, timestamp, location_name, latitude, longitude, confidence) 
                VALUES (?, ?, ?, ?, ?, ?);
        """, e.id,
             e.id, e.timestamp, e.location_name, e.latitude, e.longitude, e.confidence)

    conn.commit()
    conn.close()
    print("✅ Data synchronization done!")

if __name__ == "__main__":
    sync_data()