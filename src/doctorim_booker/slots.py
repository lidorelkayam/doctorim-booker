"""Selection from a complete, verified Doctorim availability snapshot."""

from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from zoneinfo import ZoneInfo


JERUSALEM = ZoneInfo("Asia/Jerusalem")


@dataclass(frozen=True)
class AvailabilityRoute:
    doctor_id: int
    health_plan: str
    age_group: str
    appointment_type: str


PEDIATRIC_ROUTE = AvailabilityRoute(16237, "maccabi", "under_18", "regular")


@dataclass(frozen=True)
class Slot:
    slot_id: str
    clinic_id: str
    day: date
    local_time: time


@dataclass(frozen=True)
class AvailabilitySnapshot:
    route: AvailabilityRoute
    complete: bool
    slots: tuple[Slot, ...]


def _slot_time(slot: Slot) -> datetime | None:
    if slot.local_time.tzinfo is not None:
        return None
    local = datetime.combine(slot.day, slot.local_time)
    # An unqualified wall time is unusable if it occurs twice or is skipped by DST.
    instants = set()
    for fold in (0, 1):
        candidate = local.replace(tzinfo=JERUSALEM, fold=fold).astimezone(UTC)
        if candidate.astimezone(JERUSALEM).replace(tzinfo=None) == local:
            instants.add(candidate)
    return next(iter(instants)) if len(instants) == 1 else None


def earliest_future_slot(snapshot: AvailabilitySnapshot, *, now: datetime) -> Slot | None:
    """Choose the earliest future slot across every verified clinic in the snapshot."""
    if not snapshot.complete or snapshot.route != PEDIATRIC_ROUTE or now.utcoffset() is None:
        return None
    cutoff = now.astimezone(UTC)
    seen: dict[tuple[str, str], Slot] = {}
    candidates: list[tuple[datetime, str, str, Slot]] = []
    for slot in snapshot.slots:
        instant = _slot_time(slot)
        if not slot.slot_id.strip() or not slot.clinic_id.strip() or instant is None:
            return None
        key = (slot.clinic_id, slot.slot_id)
        if key in seen:
            if seen[key] != slot:
                return None
            continue
        seen[key] = slot
        if instant > cutoff:
            candidates.append((instant, slot.clinic_id, slot.slot_id, slot))
    return min(candidates)[3] if candidates else None
