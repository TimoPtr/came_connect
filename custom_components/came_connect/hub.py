from __future__ import annotations

import contextlib
import logging
from typing import Any

from homeassistant.util import dt as dt_util

from .const import (
    PHASE_CLOSED,
    PHASE_CLOSING,
    PHASE_OPEN,
    PHASE_OPENING,
    PHASE_PARTIAL_OPEN,
    PHASE_STOPPED,
)

_LOGGER = logging.getLogger(__name__)

_VALID_PHASES = {
    PHASE_OPEN,
    PHASE_CLOSED,
    PHASE_OPENING,
    PHASE_CLOSING,
    PHASE_STOPPED,
    PHASE_PARTIAL_OPEN,
}

# /devicestatus returns one entry per state in "States". The entry tagged with
# this CommandId carries [phase, percent]. Its position differs between
# boards (third on ZLX24SA, first on ZN7), so it is looked up by tag.
STATUS_COMMAND_ID = 1
# Position used when no entry carries the tag.
_FALLBACK_STATUS_INDEX = 2


def status_index(states: Any) -> int | None:
    """Return the index of the States entry holding [phase, percent]."""
    if not isinstance(states, list):
        return None
    for index, state in enumerate(states):
        if isinstance(state, dict) and state.get("CommandId") == STATUS_COMMAND_ID:
            return index
    if len(states) > _FALLBACK_STATUS_INDEX:
        return _FALLBACK_STATUS_INDEX
    return None


def status_data(snapshot: Any) -> list:
    """Return [phase, percent] from a /devicestatus-like snapshot, or []."""
    states = snapshot.get("States") if isinstance(snapshot, dict) else None
    index = status_index(states)
    if index is None or not isinstance(states[index], dict):
        return []
    data = states[index].get("Data")
    return data if isinstance(data, list) else []


def last_error_code(snapshot: Any) -> int | None:
    """Return the last non-zero error/response code across the state entries.

    Returns 0 when the device reports codes and all of them are zero, and
    None when no entry carries a code at all (nothing is known yet).
    """
    states = snapshot.get("States") if isinstance(snapshot, dict) else None
    if not isinstance(states, list):
        return None
    result: int | None = None
    for state in states:
        if not isinstance(state, dict):
            continue
        for key in ("ErrorCode", "ResponseCode"):
            value = state.get(key)
            if isinstance(value, int) and not isinstance(value, bool):
                if value != 0:
                    result = value
                elif result is None:
                    result = 0
    return result


class CameEventHub:
    """Keeps a /devicestatus-like snapshot and applies WS updates to it."""

    def __init__(self, device_id: str) -> None:
        self._device_id = str(device_id)
        # Seed with a sane default shape (Closed / 0%)
        self._snapshot: dict[str, Any] = {
            "States": [{}, {}, {"Data": [PHASE_CLOSED, 0]}]
        }
        self._phase: int | None = PHASE_CLOSED
        self._pos: int | None = 0

    # --- helpers -------------------------------------------------------------

    def _status_entry(self) -> dict[str, Any]:
        """Return the States entry holding [phase, percent], creating it if needed."""
        states = self._snapshot.get("States")
        index = status_index(states)
        if index is None:
            states = [{}, {}, {}]
            index = _FALLBACK_STATUS_INDEX
        if not isinstance(states[index], dict):
            states[index] = {}
        entry = states[index]
        if not isinstance(entry.get("Data"), list) or len(entry["Data"]) < 2:
            entry["Data"] = [PHASE_CLOSED, 0]
        self._snapshot["States"] = states
        return entry

    # --- public API ----------------------------------------------------------

    def seed_from_devicestatus(self, js: dict[str, Any]) -> None:
        """Initialize snapshot and internal phase/pos from initial REST payload."""
        self._snapshot = dict(js or {})
        entry = self._status_entry()
        try:
            data: list[int] = entry.get("Data") or []
            self._phase = int(data[0]) if len(data) > 0 else PHASE_CLOSED
            self._pos = int(data[1]) if len(data) > 1 else 0
        except Exception:
            _LOGGER.debug(
                "Hub seed: bad payload, falling back to defaults", exc_info=True
            )
            self._phase, self._pos = PHASE_CLOSED, 0
            entry["Data"] = [self._phase, self._pos]

    def apply_event(
        self, phase: int | None, percent: int | None
    ) -> dict[str, Any] | None:
        """
        Apply a VarcoStatusUpdate (phase, percent) into the snapshot.
        Return updated snapshot or None if event not applicable.
        """
        if phase is None or phase not in _VALID_PHASES:
            return None

        # A negative percent means "not reported" (sent with the partial-open
        # phase); keep the last known position instead of clamping it to 0.
        if percent is not None and percent < 0:
            percent = None

        # If the event doesn't include a percent, derive it for steady states.
        if percent is None:
            if phase == PHASE_OPEN:
                percent = 100
            elif phase == PHASE_CLOSED:
                percent = 0

        self._phase = int(phase)

        if percent is not None:
            with contextlib.suppress(Exception):
                # clamp 0..100 just in case
                self._pos = max(0, min(100, int(percent)))

        self._status_entry()["Data"] = [
            self._phase,
            (self._pos if self._pos is not None else 0),
        ]

        with contextlib.suppress(Exception):
            self._snapshot["LastSeen"] = dt_util.utcnow().isoformat()

        return self._snapshot
