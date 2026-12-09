"""SQLite persistence and replay facade for the health ledger."""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal, InvalidOperation
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import uuid
from typing import Callable
from contextlib import closing, contextmanager
from zoneinfo import ZoneInfo

from .engine import DEFAULT_RULES, LEGACY_RULES, replay, validate_rules

DEFAULT_PROFILE = {
    "age": None,
    "sex": "",
    "height_cm": None,
    "initial_weight_kg": None,
    "target_weight_kg": None,
    "timezone": "Asia/Shanghai",
    "goals": [],
    "health_notes": "",
    "initial_normal_balance": 0,
}


def _iso_day(value: date | str) -> str:
    if isinstance(value, datetime) or not isinstance(value, (date, str)):
        raise ValueError("date must be an ISO date")
    if isinstance(value, date):
        return value.isoformat()
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError("date must be an ISO date") from exc
    if parsed.isoformat() != value:
        raise ValueError("date must be canonical YYYY-MM-DD")
    return value


def _finite(value, field: str, *, minimum: float | None = None, maximum: float | None = None) -> float:
    import math
    if isinstance(value, bool):
        raise ValueError(f"{field} must be numeric")
    try:
        out = float(value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"{field} must be numeric") from None
    if not math.isfinite(out):
        raise ValueError(f"{field} must be finite")
    if minimum is not None and out < minimum:
        raise ValueError(f"{field} must be >= {minimum}")
    if maximum is not None and out > maximum:
        raise ValueError(f"{field} must be <= {maximum}")
    return out


def _distance(value, name: str) -> str:
    try:
        distance = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ValueError(f"exercise.distances.{name} must be numeric") from None
    if not distance.is_finite() or not 0 <= distance <= 1_000_000:
        raise ValueError(f"exercise.distances.{name} must be between 0 and 1000000")
    return str(distance)


def _iso_time(value, field: str, *, optional: bool = True) -> str | None:
    from datetime import time as time_type
    if value in (None, "") and optional:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{field} must be ISO time text")
    try:
        time_type.fromisoformat(value)
    except ValueError:
        raise ValueError(f"{field} must be ISO time text") from None
    return value


def _json_default(value):
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    raise TypeError(f"unsupported value: {type(value).__name__}")


class LedgerStore:
    """Transactional raw-record store plus historical replay queries."""

    SCHEMA_VERSION = 2

    def __init__(self, path: Path | str, *, clock: Callable[[], datetime] | None = None):
        self.path = Path(path).resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.clock = clock or (lambda: datetime.now().astimezone())
        self._init_schema()

    def _connect(self):
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    @contextmanager
    def _db(self):
        db = self._connect()
        try:
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    def _init_schema(self):
        db = self._connect()
        try:
            db.execute("BEGIN IMMEDIATE")
            statements = (
                "CREATE TABLE IF NOT EXISTS ledger_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
                "CREATE TABLE IF NOT EXISTS records (id TEXT PRIMARY KEY, date TEXT NOT NULL, kind TEXT NOT NULL CHECK(kind IN ('food','exercise','health')), payload TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL)",
                "CREATE INDEX IF NOT EXISTS idx_records_date ON records(date)",
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_health_one_day ON records(date) WHERE kind='health'",
                "CREATE TABLE IF NOT EXISTS rule_versions (version INTEGER PRIMARY KEY, effective_date TEXT NOT NULL, rules TEXT NOT NULL)",
                "CREATE TABLE IF NOT EXISTS settlements (date TEXT PRIMARY KEY, settled_at TEXT NOT NULL)",
                "CREATE TABLE IF NOT EXISTS profile (id INTEGER PRIMARY KEY CHECK(id=1), payload TEXT NOT NULL)",
                "CREATE TABLE IF NOT EXISTS ledger_audit (id INTEGER PRIMARY KEY AUTOINCREMENT, action TEXT NOT NULL, record_id TEXT, at TEXT NOT NULL, payload TEXT NOT NULL)",
            )
            for statement in statements:
                db.execute(statement)
            db.execute("INSERT OR IGNORE INTO ledger_meta(key,value) VALUES('schema_version',?)", (str(self.SCHEMA_VERSION),))
            version_row = db.execute("SELECT value FROM ledger_meta WHERE key='schema_version'").fetchone()
            version = int(version_row[0])
            if version > self.SCHEMA_VERSION:
                raise ValueError(f"health ledger schema {version} is newer than supported {self.SCHEMA_VERSION}")
            if version == 1:
                self._migrate_rule_versions(db)
                db.execute("UPDATE ledger_meta SET value='2' WHERE key='schema_version'")
            db.execute("CREATE INDEX IF NOT EXISTS idx_rule_versions_effective ON rule_versions(effective_date,version)")
            if db.execute("SELECT 1 FROM rule_versions LIMIT 1").fetchone() is None:
                db.execute("INSERT INTO rule_versions(effective_date,version,rules) VALUES(?,?,?)",
                           (date.min.isoformat(), 1, json.dumps(DEFAULT_RULES, ensure_ascii=False, default=_json_default)))
            if db.execute("SELECT 1 FROM profile LIMIT 1").fetchone() is None:
                db.execute("INSERT INTO profile(id,payload) VALUES(1,?)",
                           (json.dumps(DEFAULT_PROFILE, ensure_ascii=False, default=_json_default),))
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    def _migrate_rule_versions(self, db) -> None:
        # Preserve every existing rule and its effective date. Install the new
        # defaults from today only when the old installation still uses its seed.
        old = db.execute("SELECT effective_date,version,rules FROM rule_versions").fetchall()
        db.execute("ALTER TABLE rule_versions RENAME TO rule_versions_v1")
        db.execute("CREATE TABLE rule_versions (version INTEGER PRIMARY KEY, effective_date TEXT NOT NULL, rules TEXT NOT NULL)")
        db.execute("INSERT INTO rule_versions(effective_date,version,rules) SELECT effective_date,version,rules FROM rule_versions_v1")
        db.execute("DROP TABLE rule_versions_v1")
        if len(old) == 1 and old[0][0] == date.min.isoformat() and validate_rules(json.loads(old[0][2])) == LEGACY_RULES:
            profile_row = db.execute("SELECT payload FROM profile WHERE id=1").fetchone()
            profile = json.loads(profile_row[0]) if profile_row else DEFAULT_PROFILE
            effective = self._profile_date(profile)
            db.execute("INSERT INTO rule_versions(effective_date,version,rules) VALUES(?,?,?)",
                       (effective.isoformat(), old[0][1] + 1, json.dumps(DEFAULT_RULES, default=_json_default)))

    def _now(self) -> datetime:
        value = self.clock()
        if isinstance(value, datetime):
            return value
        if isinstance(value, date):
            return datetime.combine(value, datetime.min.time())
        raise TypeError("clock must return date or datetime")

    def today(self) -> date:
        return self._profile_date(self.profile())

    def _profile_date(self, profile: dict) -> date:
        value = self._now()
        try:
            zone = ZoneInfo(profile.get("timezone", "Asia/Shanghai"))
            if value.tzinfo is None:
                # Clock convention: naive values are interpreted in profile timezone.
                value = value.replace(tzinfo=zone)
            return value.astimezone(zone).date()
        except Exception:
            return value.date()

    @staticmethod
    def _read_profile(db) -> dict:
        row = db.execute("SELECT payload FROM profile WHERE id=1").fetchone()
        return json.loads(row[0]) if row else dict(DEFAULT_PROFILE)

    def profile(self) -> dict:
        with self._db() as db:
            return self._read_profile(db)

    def save_profile(self, profile: dict) -> None:
        if not isinstance(profile, dict):
            raise ValueError("profile must be an object")
        merged = self.profile()
        merged.update(profile)
        if not isinstance(merged["goals"], list) or any(not isinstance(g, str) for g in merged["goals"]):
            raise ValueError("profile.goals must be a list of strings")
        if not isinstance(merged.get("sex"), str):
            raise ValueError("profile.sex must be text")
        for key, minimum, maximum in (("age", 1, 120), ("height_cm", 50, 260),
                                      ("initial_weight_kg", 1, 500), ("target_weight_kg", 1, 500)):
            if merged.get(key) is not None:
                _finite(merged[key], f"profile.{key}", minimum=minimum, maximum=maximum)
        initial_balance = Decimal(str(merged.get("initial_normal_balance", 0)))
        if not initial_balance.is_finite():
            raise ValueError("profile.initial_normal_balance must be finite")
        merged["initial_normal_balance"] = initial_balance
        try:
            ZoneInfo(str(merged["timezone"]))
        except Exception as exc:
            raise ValueError("profile.timezone must be a valid IANA timezone") from exc
        now = self._now().isoformat()
        with self._db() as db:
            db.execute("INSERT INTO profile(id,payload) VALUES(1,?) ON CONFLICT(id) DO UPDATE SET payload=excluded.payload",
                       (json.dumps(merged, ensure_ascii=False, default=_json_default),))
            db.execute("INSERT INTO ledger_audit(action,record_id,at,payload) VALUES(?,?,?,?)",
                       ("profile", None, now, json.dumps(merged, ensure_ascii=False, default=_json_default)))

    def _validate_record(self, record: dict) -> dict:
        if not isinstance(record, dict):
            raise ValueError("record must be an object")
        out = dict(record)
        rid = str(out.get("id", ""))
        try:
            out["id"] = str(uuid.UUID(rid))
        except (ValueError, AttributeError):
            raise ValueError("record.id must be a UUID string")
        out["date"] = _iso_day(out.get("date"))
        kind = out.get("kind")
        if kind not in {"food", "exercise", "health"}:
            raise ValueError("record.kind must be food, exercise or health")
        if kind == "food":
            allowed_meals = {"breakfast", "lunch", "dinner", "extra"}
            if out.get("meal_type") not in allowed_meals:
                raise ValueError("food.meal_type must be breakfast/lunch/dinner/extra")
            out.setdefault("meal_event_id", out["id"])
            out.setdefault("food_name", {"breakfast": "早餐", "lunch": "午餐", "dinner": "晚餐", "extra": "加餐"}[out["meal_type"]])
            out.setdefault("category", "other_extra" if out["meal_type"] == "extra" else "main_food")
            if not isinstance(out.get("meal_event_id"), str) or not out["meal_event_id"].strip():
                raise ValueError("food.meal_event_id must be nonempty text")
            if not isinstance(out.get("food_name"), str) or not out["food_name"].strip():
                raise ValueError("food.food_name must be nonempty text")
            if not isinstance(out.get("category"), str) or not out["category"].strip():
                raise ValueError("food.category must be nonempty text")
            amount = out.get("amount_cents")
            if isinstance(amount, bool) or not isinstance(amount, int) or amount < 0:
                raise ValueError("food.amount_cents must be a nonnegative integer")
            out["quantity"] = _finite(out.get("quantity", 1), "food.quantity", minimum=0.000001)
            for key in ("estimated_sugar_g", "estimated_calories"):
                out[key] = (_finite(out[key], f"food.{key}", minimum=0)
                            if out.get(key) is not None else None)
            if not isinstance(out.get("points_exempt", False), bool):
                raise ValueError("food.points_exempt must be bool")
            out.setdefault("points_exempt", False)
            for key in ("exemption_reason", "event_type", "notes"):
                if out.get(key) is not None and not isinstance(out.get(key), str):
                    raise ValueError(f"food.{key} must be text")
            if out["points_exempt"] and not (out.get("exemption_reason") or "").strip():
                raise ValueError("免积分记录请填写豁免原因。")
            out["time"] = _iso_time(out.get("time"), "food.time")
        elif kind == "exercise":
            distances = out.get("distances", {})
            if not isinstance(distances, dict):
                raise ValueError("exercise.distances must be an object")
            allowed = {"freestyle_swimming", "breaststroke_swimming", "running", "cycling"}
            if set(distances) - allowed:
                raise ValueError("exercise.distances contains an unsupported unit key")
            out["distances"] = {key: _distance(value, key) for key, value in distances.items()}
            if not any(Decimal(value) > 0 for value in out["distances"].values()):
                raise ValueError("exercise requires a positive distance")
            session_id = out.get("session_id") or out["id"]
            if not isinstance(session_id, str) or not session_id.strip() or len(session_id) > 80:
                raise ValueError("exercise.session_id must be nonempty text of at most 80 characters")
            out["session_id"] = session_id
            out["start_time"] = _iso_time(out.get("start_time"), "exercise.start_time")
            out["end_time"] = _iso_time(out.get("end_time"), "exercise.end_time")
            if out.get("duration_minutes") is not None:
                out["duration_minutes"] = _finite(out["duration_minutes"], "exercise.duration_minutes", minimum=0)
            if out.get("intensity") is not None and not isinstance(out["intensity"], str):
                raise ValueError("exercise.intensity must be text")
            if out.get("notes") is not None and not isinstance(out.get("notes"), str):
                raise ValueError("exercise.notes must be text")
        else:
            for key in ("calf_cramp", "ankle_pain", "ankle_swelling"):
                if not isinstance(out.get(key, False), bool):
                    raise ValueError(f"health.{key} must be bool")
                out.setdefault(key, False)
            if out.get("weight_kg") is not None:
                out["weight_kg"] = _finite(out["weight_kg"], "health.weight_kg", minimum=1, maximum=500)
            if out.get("sleep_hours") is not None:
                out["sleep_hours"] = _finite(out["sleep_hours"], "health.sleep_hours", minimum=0, maximum=24)
            if out.get("fatigue_level") is not None:
                if isinstance(out["fatigue_level"], bool) or not isinstance(out["fatigue_level"], int) or not 0 <= out["fatigue_level"] <= 10:
                    raise ValueError("health.fatigue_level must be an integer from 0 to 10")
            for key in ("other_symptom", "notes"):
                if out.get(key) is not None and not isinstance(out.get(key), str):
                    raise ValueError(f"health.{key} must be text")
        return out

    def save_record(self, record: dict) -> str:
        record = self._validate_record(record)
        now = self._now().isoformat()
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute("SELECT kind,payload FROM records WHERE id=?", (record["id"],)).fetchone()
            if old and old["kind"] != record["kind"]:
                raise ValueError("record kind cannot be changed")
            if record["kind"] == "exercise":
                previous_session = json.loads(old["payload"]).get("session_id") if old else None
                if previous_session and previous_session != record["session_id"]:
                    raise ValueError("exercise session cannot be changed")
                clash = db.execute("""SELECT 1 FROM records WHERE kind='exercise' AND id<>?
                    AND COALESCE(NULLIF(json_extract(payload,'$.session_id'),''),id)=? LIMIT 1""",
                    (record["id"], record["session_id"])).fetchone()
                if clash and not previous_session:
                    raise ValueError("trainings must be entered as separate sessions")
            if record["kind"] == "health":
                clash = db.execute("SELECT id FROM records WHERE date=? AND kind='health' AND id<>?", (record["date"], record["id"])).fetchone()
                if clash:
                    raise ValueError("health logs allow only one record per day")
            db.execute("""INSERT INTO records(id,date,kind,payload,created_at,updated_at)
                VALUES(?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET date=excluded.date,kind=excluded.kind,payload=excluded.payload,updated_at=excluded.updated_at""",
                       (record["id"], record["date"], record["kind"], json.dumps(record, ensure_ascii=False, default=_json_default), now, now))
            db.execute("INSERT INTO ledger_audit(action,record_id,at,payload) VALUES(?,?,?,?)",
                       ("update" if old else "create", record["id"], now, json.dumps(record, ensure_ascii=False, default=_json_default)))
        return record["id"]

    def delete_record(self, record_id: str) -> None:
        rid = str(uuid.UUID(str(record_id)))
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT payload FROM records WHERE id=?", (rid,)).fetchone()
            db.execute("DELETE FROM records WHERE id=?", (rid,))
            if row:
                db.execute("INSERT INTO ledger_audit(action,record_id,at,payload) VALUES(?,?,?,?)",
                           ("delete", rid, self._now().isoformat(), row[0]))

    def records(self, start: date, end: date) -> list[dict]:
        start_day, end_day = _iso_day(start), _iso_day(end)
        if end_day < start_day:
            raise ValueError("end must not precede start")
        with self._db() as db:
            rows = db.execute("SELECT payload FROM records WHERE date>=? AND date<=? ORDER BY date,id", (start_day, end_day)).fetchall()
        return [json.loads(row[0]) for row in rows]

    def _replay_inputs(self, end: date):
        with self._db() as db:
            db.execute("BEGIN")
            records = [json.loads(row[0]) for row in db.execute(
                "SELECT payload FROM records WHERE date<=? ORDER BY date,id", (_iso_day(end),))]
            versions = self._read_rule_versions(db)
            profile = self._read_profile(db)
        return records, versions, profile

    @staticmethod
    def _read_rule_versions(db) -> list[dict]:
        return [dict(row, rules=json.loads(row["rules"])) for row in db.execute(
            "SELECT effective_date,version,rules FROM rule_versions ORDER BY effective_date,version")]

    def rule_versions(self) -> list[dict]:
        with self._db() as db:
            return self._read_rule_versions(db)

    def save_rules(self, effective: date, rules: dict) -> int:
        if not isinstance(rules, dict):
            raise ValueError("rules must be an object")
        effective = _iso_day(effective)
        now = self._now().isoformat()
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""SELECT rules FROM rule_versions WHERE effective_date<=?
                ORDER BY effective_date DESC,version DESC LIMIT 1""", (effective,)).fetchone()
            complete_rules = validate_rules({**(json.loads(row[0]) if row else DEFAULT_RULES), **rules})
            version = db.execute("SELECT COALESCE(MAX(version),0)+1 FROM rule_versions").fetchone()[0]
            db.execute("INSERT INTO rule_versions(effective_date,version,rules) VALUES(?,?,?)",
                       (effective, version, json.dumps(complete_rules, ensure_ascii=False, default=_json_default)))
            db.execute("INSERT INTO ledger_audit(action,record_id,at,payload) VALUES(?,?,?,?)",
                       ("rules", None, now, json.dumps({"effective_date": effective, "version": version, "rules": complete_rules}, ensure_ascii=False, default=_json_default)))
        return version

    def rules(self, day: date) -> dict:
        versions = self.rule_versions()
        valid = [v for v in versions if _iso_day(v["effective_date"]) <= _iso_day(day)]
        return validate_rules(max(valid, key=lambda v: (v["effective_date"], v["version"]))["rules"] if valid else DEFAULT_RULES)

    def _replay(self, start: date, end: date):
        start_day, end_day = date.fromisoformat(_iso_day(start)), date.fromisoformat(_iso_day(end))
        if end_day < start_day:
            raise ValueError("end must not precede start")
        records, versions, profile = self._replay_inputs(end_day)
        return replay(start_day, end_day, records, versions, profile=profile)

    def _settled(self) -> set[str]:
        with self._db() as db:
            return {r[0] for r in db.execute("SELECT date FROM settlements")}

    def _finalized(self, day: date) -> bool:
        return day < self.today() or _iso_day(day) in self._settled()

    def preview(self, record: dict) -> dict:
        valid = self._validate_record(record)
        day = date.fromisoformat(valid["date"])
        records, versions, profile = self._replay_inputs(day)
        identity = valid["id"]
        records = [r for r in records if str(r.get("id", "")) != identity]
        if valid["kind"] == "health" and any(r["kind"] == "health" and r["date"] == valid["date"] for r in records):
            raise ValueError("health logs allow only one record per day")
        records.append(valid)
        daily, _, _ = replay(day, day, records, versions, profile=profile)
        out = daily[0] if daily else {"date": valid["date"], "P": Decimal("0"), "H": Decimal("0")}
        out["settled"] = self._finalized(day)
        return out

    def day(self, day: date) -> dict:
        daily, _, _ = self._replay(day, day)
        out = daily[0] if daily else {"date": _iso_day(day), "P": Decimal("0"), "H": Decimal("0")}
        out["settled"] = self._finalized(day)
        return out

    def settle(self, day: date) -> None:
        day_value = _iso_day(day)
        day_obj = date.fromisoformat(day_value)
        if day_obj > self.today():
            raise ValueError("cannot settle a future day")
        now = self._now().isoformat()
        with self._db() as db:
            cursor = db.execute("INSERT OR IGNORE INTO settlements(date,settled_at) VALUES(?,?)", (day_value, now))
            if cursor.rowcount:
                db.execute("INSERT INTO ledger_audit(action,record_id,at,payload) VALUES(?,?,?,?)",
                           ("settle", None, now, json.dumps({"date": day_value}, ensure_ascii=False)))

    def catch_up(self) -> list[str]:
        """Idempotently mark all missed ledger dates through yesterday as settled."""
        today = self.today()
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT MIN(date) FROM records").fetchone()
            first = date.fromisoformat(row[0]) if row and row[0] else None
            if first is None or first >= today:
                return []
            now = self._now().isoformat()
            dates = [date.fromordinal(n).isoformat()
                     for n in range(first.toordinal(), today.toordinal())]
            before = {row[0] for row in db.execute("SELECT date FROM settlements")}
            db.executemany("INSERT OR IGNORE INTO settlements(date,settled_at) VALUES(?,?)",
                           [(d, now) for d in dates if d not in before])
            inserted = [d for d in dates if d not in before]
            db.executemany("INSERT INTO ledger_audit(action,record_id,at,payload) VALUES('catch_up',NULL,?,?)",
                           [(now, json.dumps({"date": d}, ensure_ascii=False)) for d in inserted])
        return inserted

    def history(self, start: date, end: date) -> list[dict]:
        start_day, end_day = date.fromisoformat(_iso_day(start)), date.fromisoformat(_iso_day(end))
        daily, _, _ = self._replay(start_day, end_day)
        settled = self._settled()
        today = self.today()
        for row in daily:
            d = date.fromisoformat(row["date"])
            row["settled"] = d < today or row["date"] in settled
        return daily

    def transactions(self, start: date, end: date, *, include_pending: bool = False) -> list[dict]:
        start_day, end_day = date.fromisoformat(_iso_day(start)), date.fromisoformat(_iso_day(end))
        if end_day < start_day:
            raise ValueError("end must not precede start")
        cutoff = self.today() if include_pending else self._finalized_through()
        if start_day > cutoff:
            return []
        return self._replay(start_day, min(end_day, cutoff))[1]

    def _finalized_through(self) -> date:
        today = self.today()
        if today.isoformat() in self._settled():
            return today
        return date.fromordinal(today.toordinal() - 1)

    def lots(self) -> list[dict]:
        cutoff = self._finalized_through()
        return self._replay(cutoff, cutoff)[2]

    def export_payload(self) -> dict:
        with self._db() as db:
            db.execute("BEGIN")
            profile = json.loads(db.execute("SELECT payload FROM profile WHERE id=1").fetchone()[0])
            rules = [dict(row, rules=json.loads(row["rules"])) for row in db.execute(
                "SELECT effective_date,version,rules FROM rule_versions ORDER BY effective_date,version")]
            records = [json.loads(row[0]) for row in db.execute("SELECT payload FROM records ORDER BY date,id")]
            settlements = [row[0] for row in db.execute("SELECT date FROM settlements ORDER BY date")]
        return {"schema_version": self.SCHEMA_VERSION, "profile": profile, "rules": rules,
                "records": records, "settlements": settlements}

    def export_json(self, path: Path | str) -> None:
        target = Path(path).resolve()
        if target == self.path:
            raise ValueError("export destination must differ from the database")
        text = json.dumps(self.export_payload(), ensure_ascii=False, indent=2, default=_json_default)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=target.parent, delete=False) as handle:
                temporary = Path(handle.name)
                handle.write(text)
            os.replace(temporary, target)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def backup(self, path: Path | str) -> None:
        target = Path(path).resolve()
        target.parent.mkdir(parents=True, exist_ok=True)
        if target == self.path:
            raise ValueError("backup destination must differ from the live ledger database")
        with closing(self._connect()) as src, closing(sqlite3.connect(target)) as dst:
            src.backup(dst)

    def restore(self, path: Path | str) -> None:
        source = Path(path).resolve()
        if not source.is_file():
            raise FileNotFoundError(source)
        if source == self.path:
            return
        # Check and migrate the snapshot before asking SQLite to update the live file.
        with tempfile.TemporaryDirectory(prefix=".health-restore-", dir=self.path.parent) as folder:
            staged_path = Path(folder) / "ledger.sqlite"
            with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as src:
                with closing(sqlite3.connect(staged_path)) as staged:
                    src.backup(staged)
                    tables = {row[0] for row in staged.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                    required = {"ledger_meta", "records", "rule_versions", "settlements", "profile", "ledger_audit"}
                    if not required <= tables:
                        raise ValueError("backup is not a health-ledger database")
                    row = staged.execute("SELECT value FROM ledger_meta WHERE key='schema_version'").fetchone()
                    if row is None or not 1 <= int(row[0]) <= self.SCHEMA_VERSION:
                        raise ValueError("backup schema version is unsupported")
                    if staged.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                        raise ValueError("backup failed SQLite integrity check")
                    bad_payload = staged.execute("""
                        SELECT 1 FROM records WHERE NOT json_valid(payload)
                        UNION ALL SELECT 1 FROM profile WHERE NOT json_valid(payload)
                        UNION ALL SELECT 1 FROM rule_versions WHERE NOT json_valid(rules)
                        LIMIT 1
                    """).fetchone()
                    if bad_payload:
                        raise ValueError("backup contains invalid ledger JSON")
            staged_store = LedgerStore(staged_path, clock=self.clock)
            with closing(staged_store._connect()) as staged, closing(self._connect()) as live:
                staged.backup(live)
