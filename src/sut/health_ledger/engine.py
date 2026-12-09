"""Pure, deterministic Health Ledger rules and historical replay.

Money is integer cents, ordinary points are Decimal P, and premium credits are
integer H. This module has no storage, UI, network, clock, or personal-data access.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import json
from typing import Any

P = Decimal
ZERO = Decimal("0")
CENT = Decimal("0.01")
RUNNING_METERS_PER_LAP = Decimal("400")

DEFAULT_RULES: dict[str, Any] = {
    "breakfast_budget_cents": 1000,
    "lunch_budget_cents": 1000,
    "dinner_budget_cents": 1000,
    "points_per_yuan": Decimal("10"),
    "normal_meal_event_cap": Decimal("400"),
    "normal_daily_earn_cap": Decimal("250"),
    "positive_decay_rate": Decimal("0.8"),
    "negative_growth_rate": Decimal("1.2"),
    "normal_debt_floor": Decimal("-100"),
    "weekly_debt_reset": True,
    "freestyle_points_per_100m": Decimal("40"),
    "breaststroke_points_per_100m": Decimal("25"),
    "running_points_per_lap": Decimal("25"),
    "cycling_points_per_km": Decimal("10"),
    "premium_swimming_threshold_m": 1000,
    "premium_breaststroke_threshold_m": None,
    "premium_running_threshold_laps": 10,
    "premium_cycling_threshold_km": Decimal("50"),
    "premium_cap": 3,
    "premium_valid_days": 30,
    "premium_first_price_threshold_cents": 5000,
    "premium_second_price_threshold_cents": 20000,
    "premium_first_cost": 1,
    "premium_second_cost": 2,
    "streak_reward_enabled": True,
    "streak_days_required": 7,
}
LEGACY_RULES = {**DEFAULT_RULES, "freestyle_points_per_100m": Decimal("35"),
                "cycling_points_per_km": Decimal("12")}
SLOTS = ("breakfast", "lunch", "dinner")
DISTANCE_KEYS = frozenset({"freestyle_swimming", "breaststroke_swimming", "running", "cycling"})
TRANSACTION_TYPES = frozenset({
    "normal_exercise_earned", "normal_meal_spent", "normal_decay", "normal_debt_growth",
    "weekly_debt_reset", "premium_earned", "premium_spent", "premium_expired", "premium_shortfall",
    "manual_adjustment",
})
SOURCE_TYPES = frozenset({
    "exercise_session", "meal_event", "ledger_streak", "daily_settlement", "weekly_reset", "manual",
})


def _decimal(value: Any, name: str, minimum: Decimal | None = None) -> Decimal:
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError(f"{name} must be numeric") from None
    if not result.is_finite() or (minimum is not None and result < minimum):
        raise ValueError(f"{name} is invalid")
    return result


def _integer(value: Any, name: str, minimum: int = 0) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{name} must be an integer")
    try:
        result = int(value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"{name} must be an integer") from None
    if isinstance(value, (float, Decimal)) and value != result:
        raise ValueError(f"{name} must be an integer")
    if result < minimum:
        raise ValueError(f"{name} must be >= {minimum}")
    return result


def _date(value: Any, name: str) -> date:
    if isinstance(value, datetime):
        raise ValueError(f"{name} must be a date, not datetime")
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            result = date.fromisoformat(value)
        except ValueError:
            result = None
        if result is not None and result.isoformat() == value:
            return result
    raise ValueError(f"{name} must be canonical ISO YYYY-MM-DD")


def _time(value: Any, name: str) -> time:
    if value in (None, ""):
        return time.min
    if isinstance(value, time):
        return value.replace(tzinfo=None)
    if not isinstance(value, str):
        raise ValueError(f"{name} must be ISO time text")
    try:
        return time.fromisoformat(value).replace(tzinfo=None)
    except ValueError:
        raise ValueError(f"{name} must be ISO time text") from None


def validate_rules(rules: dict[str, Any] | None) -> dict[str, Any]:
    """Merge a partial flat rule patch with defaults and validate all values."""
    if rules is None:
        rules = {}
    if not isinstance(rules, dict):
        raise ValueError("rules must be a dict")
    unknown = set(rules) - set(DEFAULT_RULES)
    if unknown:
        raise ValueError(f"unknown rule keys: {', '.join(sorted(unknown))}")
    out = {**DEFAULT_RULES, **rules}
    integer_keys = (
        "breakfast_budget_cents", "lunch_budget_cents", "dinner_budget_cents",
        "premium_swimming_threshold_m", "premium_running_threshold_laps", "premium_cap",
        "premium_valid_days", "premium_first_price_threshold_cents", "premium_second_price_threshold_cents",
        "premium_first_cost", "premium_second_cost", "streak_days_required",
    )
    decimal_keys = (
        "points_per_yuan", "normal_meal_event_cap", "normal_daily_earn_cap", "positive_decay_rate",
        "negative_growth_rate", "normal_debt_floor", "freestyle_points_per_100m",
        "breaststroke_points_per_100m", "running_points_per_lap", "cycling_points_per_km",
        "premium_cycling_threshold_km",
    )
    for key in integer_keys:
        out[key] = _integer(out[key], key)
    if out["premium_breaststroke_threshold_m"] is not None:
        out["premium_breaststroke_threshold_m"] = _integer(
            out["premium_breaststroke_threshold_m"], "premium_breaststroke_threshold_m", minimum=1
        )
    for key in decimal_keys:
        out[key] = _decimal(out[key], key)
    if any(out[k] < 0 for k in ("points_per_yuan", "normal_meal_event_cap", "normal_daily_earn_cap")):
        raise ValueError("points and caps must be nonnegative")
    if out["positive_decay_rate"] < 0 or out["positive_decay_rate"] > 1:
        raise ValueError("positive_decay_rate must be between 0 and 1")
    if out["negative_growth_rate"] < 1:
        raise ValueError("negative_growth_rate must be at least 1")
    if any(out[k] <= 0 for k in (
        "freestyle_points_per_100m", "breaststroke_points_per_100m", "running_points_per_lap",
        "cycling_points_per_km", "premium_cycling_threshold_km",
    )):
        raise ValueError("exercise rules must be positive")
    if out["normal_debt_floor"] > 0:
        raise ValueError("normal_debt_floor must be nonpositive")
    for key in ("premium_valid_days", "streak_days_required", "premium_swimming_threshold_m",
                "premium_running_threshold_laps"):
        if out[key] < 1:
            raise ValueError(f"{key} must be positive")
    if out["premium_valid_days"] > 36500:
        raise ValueError("premium_valid_days must be at most 36500")
    if out["premium_second_cost"] < out["premium_first_cost"]:
        raise ValueError("second premium cost must not be lower than first")
    if out["premium_second_price_threshold_cents"] <= out["premium_first_price_threshold_cents"]:
        raise ValueError("second premium threshold must exceed first")
    for key in ("weekly_debt_reset", "streak_reward_enabled"):
        if not isinstance(out[key], bool):
            raise ValueError(f"{key} must be a bool")
    return out


def _versions(rows: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    result = []
    for item in rows or []:
        if not isinstance(item, dict) or "effective_date" not in item:
            raise ValueError("each rule version requires effective_date")
        patch = item.get("rules", {})
        result.append({
            "effective_date": _date(item["effective_date"], "effective_date"),
            "version": _integer(item.get("version", 1), "version", minimum=1),
            "rules": validate_rules(patch),
        })
    result.sort(key=lambda row: (row["effective_date"], row["version"]))
    if len({row["version"] for row in result}) != len(result):
        raise ValueError("rule versions must be unique")
    return result


def _rules_for(day: date, versions: list[dict[str, Any]]) -> tuple[int, dict[str, Any]]:
    active = [row for row in versions if row["effective_date"] <= day]
    if not active:
        return 1, validate_rules(None)
    row = active[-1]
    return row["version"], row["rules"]


def _normalize_records(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not isinstance(records, list):
        raise ValueError("records must be a list")
    normalized: list[dict[str, Any]] = []
    seen: dict[tuple[str, str], str] = {}
    for source in records:
        if not isinstance(source, dict):
            raise ValueError("record must be a dict")
        kind = source.get("kind")
        if kind not in {"food", "exercise", "health"}:
            raise ValueError("record kind must be food, exercise or health")
        record_day = _date(source.get("date"), "record.date")
        raw_id = source.get("id")
        if raw_id is None or not str(raw_id).strip():
            raise ValueError(f"{kind} record requires id")
        record_id = str(raw_id)
        fingerprint = json.dumps(source, sort_keys=True, ensure_ascii=False, default=str)
        dedupe = (kind, record_id)
        if dedupe in seen:
            if seen[dedupe] != fingerprint:
                raise ValueError(f"conflicting duplicate record id: {record_id}")
            continue
        seen[dedupe] = fingerprint
        row = dict(source, _day=record_day, _id=record_id)
        exempt = source.get("points_exempt", False)
        if not isinstance(exempt, bool):
            raise ValueError("points_exempt must be bool")
        row["_exempt"] = exempt
        if kind == "food":
            meal_type = source.get("meal_type")
            if meal_type not in {*SLOTS, "extra"}:
                raise ValueError("food meal_type must be breakfast/lunch/dinner/extra")
            event_id = source.get("meal_event_id")
            if event_id is None or not str(event_id).strip():
                raise ValueError("food record requires meal_event_id")
            if not source.get("category"):
                raise ValueError("food record requires category")
            row["_event_id"] = str(event_id)
            row["_amount_cents"] = _integer(source.get("amount_cents", 0), "amount_cents")
            row["_time"] = _time(source.get("time"), "food.time")
        elif kind == "exercise":
            row["_time"] = _time(source.get("start_time"), "exercise.start_time")
            row["_session_id"] = str(source.get("session_id") or record_id)
            distances = source.get("distances", {})
            if not isinstance(distances, dict):
                raise ValueError("exercise distances must be a dict")
            unknown = set(distances) - DISTANCE_KEYS
            if unknown:
                raise ValueError(f"unknown exercise distances: {', '.join(sorted(unknown))}")
            row["_distances"] = {key: _decimal(value, key, ZERO) for key, value in distances.items()}
        normalized.append(row)
    return normalized


def _transaction(day: date, points_type: str, transaction_type: str, amount: Decimal | int,
                 source_type: str, source_id: str, version: int, **extra) -> dict[str, Any]:
    if points_type not in {"P", "H"} or transaction_type not in TRANSACTION_TYPES or source_type not in SOURCE_TYPES:
        raise ValueError("invalid transaction fields")
    value = _decimal(amount, "transaction.amount") if points_type == "P" else _integer(amount, "transaction.amount")
    return {"date": day.isoformat(), "points_type": points_type, "transaction_type": transaction_type,
            "amount": value, "source_type": source_type, "source_id": str(source_id),
            "rule_version": version, **extra}


def _exercise_points(distances: dict[str, Decimal], rules: dict[str, Any]) -> Decimal:
    return (
        distances.get("freestyle_swimming", ZERO) * rules["freestyle_points_per_100m"] / 100
        + distances.get("breaststroke_swimming", ZERO) * rules["breaststroke_points_per_100m"] / 100
        + distances.get("running", ZERO) / RUNNING_METERS_PER_LAP * rules["running_points_per_lap"]
        + distances.get("cycling", ZERO) * rules["cycling_points_per_km"]
    )


def _exercise_qualifies_h(distances: dict[str, Decimal], rules: dict[str, Any]) -> bool:
    return (
        distances.get("freestyle_swimming", ZERO) >= rules["premium_swimming_threshold_m"]
        or distances.get("breaststroke_swimming", ZERO) >= (
            rules["premium_breaststroke_threshold_m"] or rules["premium_swimming_threshold_m"]
        )
        or distances.get("running", ZERO) / RUNNING_METERS_PER_LAP >= rules["premium_running_threshold_laps"]
        or distances.get("cycling", ZERO) >= rules["premium_cycling_threshold_km"]
    )


def replay(start: date, end: date, records: list[dict[str, Any]], versions: list[dict[str, Any]],
           profile: dict[str, Any] | None = None) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Replay inclusively from earliest supplied record so P/H balances, streaks and lots carry forward."""
    first, last = _date(start, "start"), _date(end, "end")
    if last < first:
        raise ValueError("end must not precede start")
    rows = _normalize_records(records)
    rule_versions = _versions(versions)
    prior_days = [row["_day"] for row in rows if row["_day"] < first]
    sim_start = min(prior_days) if prior_days else first
    if (last - sim_start).days > 36600:
        raise ValueError("replay span exceeds 100 years")
    by_day: dict[date, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        if row["_day"] <= last:
            by_day[row["_day"]].append(row)

    balance = _decimal((profile or {}).get("initial_normal_balance", 0), "initial_normal_balance")
    streak = 0
    previous_effective: date | None = None
    lots: list[dict[str, Any]] = []
    daily_out: list[dict[str, Any]] = []
    all_transactions: list[dict[str, Any]] = []
    day = sim_start
    while day <= last:
        version, rules = _rules_for(day, rule_versions)
        txs: list[dict[str, Any]] = []
        pre_reset_balance = balance
        if rules["weekly_debt_reset"] and day.weekday() == 0 and balance < ZERO:
            txs.append(_transaction(day, "P", "weekly_debt_reset", -balance, "weekly_reset", day.isoformat(), version))
            balance = ZERO
        opening_p = balance
        opening_h = sum(lot["remaining_amount"] for lot in lots)
        expired_h = 0
        for lot in lots:
            if lot["remaining_amount"] > 0 and date.fromisoformat(lot["expires_at"]) <= day:
                expired = lot["remaining_amount"]
                lot["remaining_amount"] = 0
                expired_h += expired
                txs.append(_transaction(day, "H", "premium_expired", expired,
                                       "daily_settlement", day.isoformat(), version, lot_id=lot["id"]))

        today_records = by_day.get(day, [])
        foods = [r for r in today_records if r["kind"] == "food"]
        exercises = [r for r in today_records if r["kind"] == "exercise"]
        health_records = [r for r in today_records if r["kind"] == "health"]
        food_total = sum(r["_amount_cents"] for r in foods)
        standard_spend = sum(r["_amount_cents"] for r in foods if r["meal_type"] in SLOTS)
        extra_spend = sum(r["_amount_cents"] for r in foods if r["meal_type"] == "extra")

        grouped_meals: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        for food in foods:
            grouped_meals[(food["meal_type"], food["_event_id"])].append(food)
        meals = []
        for (meal_type, event_id), items in grouped_meals.items():
            if len({item["_day"] for item in items}) != 1:
                raise ValueError(f"meal_event_id spans dates: {event_id}")
            eligible = [item for item in items if not item["_exempt"]]
            meals.append({"meal_type": meal_type, "event_id": event_id,
                          "amount": sum(item["_amount_cents"] for item in eligible),
                          "time": min(item["_time"] for item in items), "exempt": not bool(eligible)})
        meals.sort(key=lambda m: (m["time"], m["event_id"]))

        grouped_sessions: dict[str, dict[str, Any]] = {}
        for item in exercises:
            session_id = item["_session_id"]
            session = grouped_sessions.setdefault(
                session_id, {"session_id": session_id, "time": item["_time"], "distances": defaultdict(Decimal)}
            )
            session["time"] = min(session["time"], item["_time"])
            for key, distance in item["_distances"].items():
                session["distances"][key] += distance
        sessions = sorted(grouped_sessions.values(), key=lambda s: (s["time"], s["session_id"]))
        events = ([(session["time"], 0, session["session_id"], "exercise", session) for session in sessions]
                  + [(meal["time"], 1, meal["event_id"], "food", meal) for meal in meals])
        events.sort(key=lambda e: (e[0], e[1], e[2]))

        slot_remaining = {slot: rules[f"{slot}_budget_cents"] for slot in SLOTS}
        raw_p = earned_p = spent_p = ZERO
        earned_h = spent_h = premium_shortfall = high_value_count = premium_demand = 0
        exercise_cap_remaining = rules["normal_daily_earn_cap"]
        for _, _, source_id, event_kind, event in events:
            if event_kind == "exercise":
                raw_points = _exercise_points(event["distances"], rules)
                credited = min(raw_points, exercise_cap_remaining)
                exercise_cap_remaining -= credited
                raw_p += raw_points
                earned_p += credited
                if raw_points > ZERO:
                    txs.append(_transaction(day, "P", "normal_exercise_earned", credited,
                                           "exercise_session", source_id, version, raw_amount=raw_points))
                if _exercise_qualifies_h(event["distances"], rules):
                    available = sum(lot["remaining_amount"] for lot in lots)
                    award = 1 if available < rules["premium_cap"] else 0
                    if award:
                        earned_h += award
                        lot_id = f"{day.isoformat()}:{source_id}:exercise"
                        timestamp = datetime.combine(day, event["time"]).isoformat()
                        lots.append({"id": lot_id, "earned_at": timestamp,
                                     "expires_at": (day + timedelta(days=rules["premium_valid_days"])).isoformat(),
                                     "source_type": "exercise_session", "source_id": str(source_id),
                                     "initial_amount": award, "remaining_amount": award, "created_at": timestamp})
                    txs.append(_transaction(day, "H", "premium_earned", award,
                                           "exercise_session", source_id, version, raw_amount=1,
                                           lot_id=lot_id if award else None))
                continue

            amount = event["amount"]
            if event["exempt"] or amount <= 0:
                continue
            meal_type = event["meal_type"]
            if meal_type == "extra":
                cost = Decimal(amount) / 100 * rules["points_per_yuan"]
            else:
                covered_cents = min(slot_remaining[meal_type], amount)
                slot_remaining[meal_type] -= covered_cents
                excess_yuan = Decimal(amount - covered_cents) / 100
                cost = min(rules["normal_meal_event_cap"], excess_yuan * rules["points_per_yuan"])
            spent_p += cost
            if cost > ZERO:
                txs.append(_transaction(day, "P", "normal_meal_spent", cost,
                                       "meal_event", event["event_id"], version, raw_amount=cost))

            # Only a main-meal event may use H; extra drinks/snacks never do.
            demand = 0
            if meal_type in SLOTS:
                if amount > rules["premium_second_price_threshold_cents"]:
                    demand = rules["premium_second_cost"]
                elif amount > rules["premium_first_price_threshold_cents"]:
                    demand = rules["premium_first_cost"]
            if demand:
                high_value_count += 1
                premium_demand += demand
                remaining = demand
                eligible_lots = sorted(
                    (lot for lot in lots if lot["remaining_amount"] > 0),
                    key=lambda lot: (lot["expires_at"], lot["earned_at"], lot["id"]),
                )
                for lot in eligible_lots:
                    used = min(lot["remaining_amount"], remaining)
                    if not used:
                        continue
                    lot["remaining_amount"] -= used
                    remaining -= used
                    spent_h += used
                    txs.append(_transaction(day, "H", "premium_spent", used, "meal_event",
                                           event["event_id"], version, lot_id=lot["id"]))
                    if not remaining:
                        break
                premium_shortfall += remaining
                if remaining:
                    txs.append(_transaction(day, "H", "premium_shortfall", 0, "meal_event",
                                            source_id, version, missing_amount=remaining))

        effective_day = bool(today_records)
        if effective_day:
            streak = streak + 1 if previous_effective and (day - previous_effective).days == 1 else 1
            previous_effective = day
        else:
            streak = 0
            previous_effective = None
        streak_reward_h = 0
        if (effective_day and rules["streak_reward_enabled"] and streak % rules["streak_days_required"] == 0
                and sum(lot["remaining_amount"] for lot in lots) < rules["premium_cap"]):
            streak_reward_h = 1
            earned_h += 1
            lot_id = f"{day.isoformat()}:streak:{streak}"
            timestamp = datetime.combine(day, time.max).isoformat()
            lots.append({"id": lot_id, "earned_at": timestamp,
                         "expires_at": (day + timedelta(days=rules["premium_valid_days"])).isoformat(),
                         "source_type": "ledger_streak", "source_id": day.isoformat(),
                         "initial_amount": 1, "remaining_amount": 1, "created_at": timestamp})
            txs.append(_transaction(day, "H", "premium_earned", 1, "ledger_streak",
                                   day.isoformat(), version, lot_id=lot_id))

        closing_p = opening_p + earned_p - spent_p
        multiplier = rules["positive_decay_rate"] if closing_p >= ZERO else rules["negative_growth_rate"]
        uncapped_next = closing_p * multiplier
        next_balance = max(rules["normal_debt_floor"], uncapped_next).quantize(CENT, rounding=ROUND_HALF_UP)
        movement = next_balance - closing_p
        if movement:
            tx_type = "normal_decay" if closing_p >= ZERO else "normal_debt_growth"
            txs.append(_transaction(day, "P", tx_type, movement, "daily_settlement", day.isoformat(), version))

        daily = {
            "date": day.isoformat(), "settled": True,
            "opening_normal_balance": opening_p, "normal_points_raw": raw_p,
            "normal_points_earned": earned_p, "normal_points_spent": spent_p,
            "closing_normal_balance": closing_p, "uncapped_next_normal_balance": uncapped_next,
            "normal_balance_before_weekly_reset": pre_reset_balance, "next_normal_balance": next_balance,
            "opening_premium_balance": opening_h, "premium_points_earned": earned_h,
            "premium_points_spent": spent_h, "premium_points_expired": expired_h,
            "closing_premium_balance": sum(lot["remaining_amount"] for lot in lots),
            "premium_shortfall": premium_shortfall, "total_food_spending": food_total,
            "standard_meal_spending": standard_spend, "extra_food_spending": extra_spend,
            "high_value_meal_count": high_value_count, "premium_demand": premium_demand,
            "health_record_count": len(health_records), "valid_record_count": len(today_records),
            "effective_day": effective_day, "streak_days": streak, "streak_reward_h": streak_reward_h,
            "exercise_points_raw": raw_p, "exercise_points_credited": earned_p,
            "food_points_spent": spent_p, "rule_version": version,
            "points_p": max(rules["normal_debt_floor"], closing_p),
            "points_h": sum(lot["remaining_amount"] for lot in lots),
            "amount_cents": food_total,
        }
        balance = next_balance
        if day >= first:
            daily_out.append(daily)
            all_transactions.extend(txs)
        if day == last:
            break
        day += timedelta(days=1)

    return daily_out, all_transactions, lots


__all__ = ["DEFAULT_RULES", "validate_rules", "replay", "RUNNING_METERS_PER_LAP", "TRANSACTION_TYPES", "SOURCE_TYPES"]
