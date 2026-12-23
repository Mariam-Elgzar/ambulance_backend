"""Idempotent schema migrations that preserve existing data in SQLite/SQL DBs."""
from math import cos, radians, sin, sqrt
from sqlalchemy import inspect, text
from sqlalchemy.engine import Engine

from .database import Base, engine as default_engine
from .logging_config import logger


def _haversine_meters(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371000.0
    phi1, phi2 = radians(lat1), radians(lat2)
    dphi = radians(lat2 - lat1)
    dlambda = radians(lon2 - lon1)
    a = sin(dphi / 2) ** 2 + cos(phi1) * cos(phi2) * sin(dlambda / 2) ** 2
    return 2 * r * sqrt(a)


def _ensure_columns(conn, table_name: str, columns_sql: dict[str, str]) -> None:
    inspector = inspect(conn)
    if table_name not in inspector.get_table_names():
        return
    existing = {col["name"] for col in inspector.get_columns(table_name)}
    for col_name, col_def in columns_sql.items():
        if col_name not in existing:
            conn.execute(text(f"ALTER TABLE {table_name} ADD COLUMN {col_name} {col_def}"))
            logger.info("Migration added column %s.%s", table_name, col_name)


def _migrate_remove_plate_number_sqlite(conn) -> None:
    """
    Remove plate_number column from ambulances and ambulance_events while preserving
    all existing rows (copying legacy plate_number into tracker_id if present).
    """
    if conn.dialect.name != "sqlite":
        return

    # 1. Ambulances
    amb_cols = conn.execute(text("PRAGMA table_info(ambulances)")).fetchall()
    amb_col_names = {c[1] for c in amb_cols}
    if "plate_number" in amb_col_names:
        logger.info("Migrating ambulances table: removing plate_number -> tracker_id")
        conn.execute(text("PRAGMA foreign_keys=OFF"))
        conn.execute(
            text(
                """
                CREATE TABLE ambulances_new (
                    id INTEGER NOT NULL PRIMARY KEY,
                    tracker_id VARCHAR UNIQUE,
                    latitude FLOAT NOT NULL,
                    longitude FLOAT NOT NULL,
                    status VARCHAR NOT NULL DEFAULT 'available',
                    priority INTEGER NOT NULL DEFAULT 1,
                    speed_kmh FLOAT,
                    heading FLOAT,
                    road_id INTEGER REFERENCES roads(id) ON DELETE SET NULL,
                    is_simulated BOOLEAN NOT NULL DEFAULT 0,
                    last_seen DATETIME NOT NULL,
                    last_detected_at DATETIME,
                    created_at DATETIME NOT NULL
                )
                """
            )
        )
        src_expr = "COALESCE(tracker_id, plate_number)" if "tracker_id" in amb_col_names else "plate_number"
        conn.execute(
            text(
                f"""
                INSERT INTO ambulances_new (
                    id, tracker_id, latitude, longitude, status, priority,
                    speed_kmh, heading, road_id, is_simulated, last_seen, last_detected_at, created_at
                )
                SELECT
                    id, {src_expr}, latitude, longitude, status, COALESCE(priority, 1),
                    CASE WHEN speed_kmh = 0.0 AND last_detected_at IS NULL THEN NULL ELSE speed_kmh END,
                    CASE WHEN heading = 0.0 AND last_detected_at IS NULL THEN NULL ELSE heading END,
                    road_id, is_simulated, last_seen, last_detected_at, created_at
                FROM ambulances
                """
            )
        )
        conn.execute(text("DROP TABLE ambulances"))
        conn.execute(text("ALTER TABLE ambulances_new RENAME TO ambulances"))
        conn.execute(text("DROP INDEX IF EXISTS ix_ambulances_plate_number"))
        conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS ix_ambulances_tracker_id ON ambulances (tracker_id)"))
        conn.execute(text("PRAGMA foreign_keys=ON"))

    # 2. Ambulance Events
    ev_cols = conn.execute(text("PRAGMA table_info(ambulance_events)")).fetchall()
    ev_col_names = {c[1] for c in ev_cols}
    if "plate_number" in ev_col_names:
        logger.info("Migrating ambulance_events table: removing plate_number -> tracker_id")
        conn.execute(text("PRAGMA foreign_keys=OFF"))
        conn.execute(
            text(
                """
                CREATE TABLE ambulance_events_new (
                    id INTEGER NOT NULL PRIMARY KEY,
                    timestamp DATETIME NOT NULL,
                    detected_at DATETIME,
                    ambulance_id INTEGER REFERENCES ambulances(id) ON DELETE SET NULL,
                    tracker_id VARCHAR,
                    camera_id VARCHAR,
                    camera_location VARCHAR,
                    traffic_light_id INTEGER REFERENCES traffic_lights(id) ON DELETE SET NULL,
                    location_name VARCHAR,
                    latitude FLOAT,
                    longitude FLOAT,
                    image_path VARCHAR,
                    confidence FLOAT,
                    data_quality TEXT,
                    user_id INTEGER REFERENCES users(id) ON DELETE SET NULL
                )
                """
            )
        )
        ev_src = "COALESCE(tracker_id, plate_number)" if "tracker_id" in ev_col_names else "plate_number"
        conn.execute(
            text(
                f"""
                INSERT INTO ambulance_events_new (
                    id, timestamp, detected_at, ambulance_id, tracker_id, camera_id,
                    camera_location, traffic_light_id, location_name, latitude, longitude,
                    image_path, confidence, data_quality, user_id
                )
                SELECT
                    id, timestamp, detected_at, ambulance_id, {ev_src}, camera_id,
                    camera_location, traffic_light_id, location_name, latitude, longitude,
                    image_path, confidence, data_quality, user_id
                FROM ambulance_events
                """
            )
        )
        conn.execute(text("DROP TABLE ambulance_events"))
        conn.execute(text("ALTER TABLE ambulance_events_new RENAME TO ambulance_events"))
        conn.execute(text("DROP INDEX IF EXISTS ix_ambulance_events_plate_number"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_ambulance_events_tracker_id ON ambulance_events (tracker_id)"))
        conn.execute(text("PRAGMA foreign_keys=ON"))


def _ensure_indexes(conn) -> None:
    index_statements = [
        "CREATE INDEX IF NOT EXISTS ix_ambulance_events_timestamp ON ambulance_events (timestamp)",
        "CREATE INDEX IF NOT EXISTS ix_ambulance_events_location_name ON ambulance_events (location_name)",
        "CREATE INDEX IF NOT EXISTS ix_ambulance_events_ambulance_id ON ambulance_events (ambulance_id)",
        "CREATE INDEX IF NOT EXISTS ix_ambulance_events_tracker_id ON ambulance_events (tracker_id)",
        "CREATE INDEX IF NOT EXISTS ix_traffic_lights_is_emergency_override ON traffic_lights (is_emergency_override)",
        "CREATE UNIQUE INDEX IF NOT EXISTS ix_traffic_lights_osm_node_id ON traffic_lights (osm_node_id)",
        "CREATE INDEX IF NOT EXISTS ix_ambulances_status ON ambulances (status)",
        "CREATE INDEX IF NOT EXISTS ix_ambulances_last_seen ON ambulances (last_seen)",
        "CREATE UNIQUE INDEX IF NOT EXISTS ix_ambulances_tracker_id ON ambulances (tracker_id)",
        "CREATE INDEX IF NOT EXISTS ix_intersections_is_emergency_mode ON intersections (is_emergency_mode)",
        "CREATE INDEX IF NOT EXISTS ix_roads_intersection_id ON roads (intersection_id)",
        "CREATE INDEX IF NOT EXISTS ix_passages_light ON ambulance_passages (traffic_light_id)",
        "CREATE INDEX IF NOT EXISTS ix_passages_intersection ON ambulance_passages (intersection_id)",
        "CREATE INDEX IF NOT EXISTS ix_traffic_stats_light_ts ON traffic_statistics_events (traffic_light_id, event_timestamp)",
        "CREATE INDEX IF NOT EXISTS ix_traffic_stats_inter_ts ON traffic_statistics_events (intersection_id, event_timestamp)",
        "CREATE INDEX IF NOT EXISTS ix_traffic_stats_session_ts ON traffic_statistics_events (session_id, event_timestamp)",
        "CREATE UNIQUE INDEX IF NOT EXISTS ux_traffic_stats_cam_event ON traffic_statistics_events (camera_id, event_id) WHERE event_id IS NOT NULL",
        "CREATE UNIQUE INDEX IF NOT EXISTS ix_monitoring_sessions_uid ON monitoring_sessions (session_uid)",
        "CREATE INDEX IF NOT EXISTS ix_monitoring_sessions_cam_status ON monitoring_sessions (camera_id, status)",
    ]
    for stmt in index_statements:
        conn.execute(text(stmt))


def _backfill_intersections_if_missing(conn) -> None:
    lights = conn.execute(
        text("SELECT id, name, latitude, longitude, current_state FROM traffic_lights ORDER BY id")
    ).fetchall()
    if not lights:
        return

    linked_ids = {
        row[0]
        for row in conn.execute(text("SELECT traffic_light_id FROM intersection_lights")).fetchall()
    }
    unlinked = [l for l in lights if l[0] not in linked_ids]
    if not unlinked:
        return

    visited = set()
    clusters = []
    for i, l1 in enumerate(unlinked):
        if l1[0] in visited:
            continue
        cluster = [l1]
        visited.add(l1[0])
        for l2 in unlinked[i + 1 :]:
            if l2[0] in visited:
                continue
            if _haversine_meters(l1[2], l1[3], l2[2], l2[3]) <= 100.0:
                cluster.append(l2)
                visited.add(l2[0])
        clusters.append(cluster)

    for cluster in clusters:
        avg_lat = sum(l[2] for l in cluster) / len(cluster)
        avg_lng = sum(l[3] for l in cluster) / len(cluster)
        base_name = f"Intersection - {cluster[0][1]}"
        existing_inter = conn.execute(
            text("SELECT id FROM intersections WHERE name = :name"), {"name": base_name}
        ).fetchone()
        if existing_inter:
            inter_id = existing_inter[0]
        else:
            conn.execute(
                text(
                    "INSERT INTO intersections (name, latitude, longitude, phase_state, is_emergency_mode, updated_at) "
                    "VALUES (:name, :lat, :lng, 'normal', 0, CURRENT_TIMESTAMP)"
                ),
                {"name": base_name, "lat": avg_lat, "lng": avg_lng},
            )
            inter_id = conn.execute(text("SELECT last_insert_rowid()")).scalar()

        green_seen = False
        for order, light in enumerate(cluster):
            conn.execute(
                text(
                    "INSERT OR IGNORE INTO intersection_lights (intersection_id, traffic_light_id, phase_order, phase_group) "
                    "VALUES (:iid, :lid, :ord, :grp)"
                ),
                {"iid": inter_id, "lid": light[0], "ord": order, "grp": order},
            )
            if light[4] in ("green", "yellow"):
                if not green_seen:
                    green_seen = True
                    conn.execute(
                        text("UPDATE intersections SET active_light_id = :lid WHERE id = :iid"),
                        {"lid": light[0], "iid": inter_id},
                    )
                else:
                    conn.execute(
                        text(
                            "UPDATE traffic_lights SET current_state = 'red', is_emergency_override = 0 "
                            "WHERE id = :lid"
                        ),
                        {"lid": light[0]},
                    )


def _backfill_phase_groups_if_zero(conn) -> None:
    rows = conn.execute(
        text(
            "SELECT intersection_id, COUNT(*), MIN(phase_group), MAX(phase_group) "
            "FROM intersection_lights GROUP BY intersection_id"
        )
    ).fetchall()
    for inter_id, cnt, min_g, max_g in rows:
        if cnt > 1 and min_g == 0 and max_g == 0:
            conn.execute(
                text(
                    "UPDATE intersection_lights SET phase_group = phase_order "
                    "WHERE intersection_id = :iid"
                ),
                {"iid": inter_id},
            )


def run_migrations(target_engine: Engine | None = None) -> None:
    eng = target_engine or default_engine
    from . import models  # noqa: F401

    Base.metadata.create_all(bind=eng)

    with eng.begin() as conn:
        _ensure_columns(conn, "users", {"is_active": "BOOLEAN NOT NULL DEFAULT 1"})

        _ensure_columns(
            conn,
            "traffic_lights",
            {
                "osm_node_id": "VARCHAR",
                "approach_heading": "FLOAT",
                "direction_label": "VARCHAR",
                "pedestrian_override": "BOOLEAN NOT NULL DEFAULT 0",
                "controlled_by_ambulance_id": "INTEGER REFERENCES ambulances(id) ON DELETE SET NULL",
                "override_expires_at": "DATETIME",
                "state_entered_at": "DATETIME",
            },
        )

        _ensure_columns(
            conn,
            "intersections",
            {
                "latitude": "FLOAT",
                "longitude": "FLOAT",
                "active_light_id": "INTEGER REFERENCES traffic_lights(id) ON DELETE SET NULL",
                "phase_state": "VARCHAR NOT NULL DEFAULT 'normal'",
                "target_light_id": "INTEGER",
                "phase_started_at": "DATETIME",
                "clearance_ends_at": "DATETIME",
                "is_emergency_mode": "BOOLEAN NOT NULL DEFAULT 0",
                "updated_at": "DATETIME",
            },
        )

        _ensure_columns(
            conn,
            "intersection_lights",
            {
                "phase_order": "INTEGER NOT NULL DEFAULT 0",
                "phase_group": "INTEGER NOT NULL DEFAULT 0",
                "direction_label": "VARCHAR",
            },
        )

        _ensure_columns(
            conn,
            "roads",
            {
                "intersection_id": "INTEGER REFERENCES intersections(id) ON DELETE SET NULL",
                "direction_label": "VARCHAR",
                "start_latitude": "FLOAT",
                "start_longitude": "FLOAT",
                "end_latitude": "FLOAT",
                "end_longitude": "FLOAT",
                "waypoints_json": "TEXT",
                "vehicle_count": "INTEGER",
                "traffic_density": "FLOAT",
                "average_speed_kmh": "FLOAT",
                "is_standstill": "BOOLEAN NOT NULL DEFAULT 0",
                "last_observation_at": "DATETIME",
            },
        )

        _ensure_columns(
            conn,
            "ambulances",
            {
                "tracker_id": "VARCHAR",
                "priority": "INTEGER NOT NULL DEFAULT 1",
                "last_detected_at": "DATETIME",
                "route_waypoints_json": "TEXT",
            },
        )

        _ensure_columns(
            conn,
            "emergency_operations",
            {
                "previous_signal_state": "VARCHAR",
            },
        )

        _ensure_columns(
            conn,
            "ambulance_passages",
            {
                "passage_direction": "VARCHAR",
                "previous_signal_state": "VARCHAR",
                "emergency_started_at": "DATETIME",
                "emergency_ended_at": "DATETIME",
                "confirmed": "BOOLEAN NOT NULL DEFAULT 1",
            },
        )

        _ensure_columns(
            conn,
            "ambulance_events",
            {
                "detected_at": "DATETIME",
                "ambulance_id": "INTEGER REFERENCES ambulances(id) ON DELETE SET NULL",
                "tracker_id": "VARCHAR",
                "camera_id": "VARCHAR",
                "camera_location": "VARCHAR",
                "traffic_light_id": "INTEGER REFERENCES traffic_lights(id) ON DELETE SET NULL",
                "data_quality": "TEXT",
            },
        )

        _ensure_columns(
            conn,
            "cameras",
            {
                "assignment_version": "INTEGER NOT NULL DEFAULT 1",
                "assigned_at": "DATETIME",
                "last_detection_at": "DATETIME",
            },
        )

        _ensure_columns(
            conn,
            "traffic_statistics_events",
            {
                "session_id": "INTEGER REFERENCES monitoring_sessions(id) ON DELETE SET NULL",
                "source_type": "VARCHAR",
            },
        )

        _migrate_remove_plate_number_sqlite(conn)

        conn.execute(
            text(
                "UPDATE traffic_lights SET state_entered_at = COALESCE(updated_at, CURRENT_TIMESTAMP) "
                "WHERE state_entered_at IS NULL"
            )
        )
        conn.execute(
            text(
                "UPDATE intersections SET phase_started_at = COALESCE(updated_at, CURRENT_TIMESTAMP), "
                "updated_at = COALESCE(updated_at, CURRENT_TIMESTAMP) WHERE phase_started_at IS NULL"
            )
        )

        _ensure_indexes(conn)
        _backfill_intersections_if_missing(conn)
        _backfill_phase_groups_if_zero(conn)


if __name__ == "__main__":
    run_migrations()
    print("Migrations applied successfully.")
