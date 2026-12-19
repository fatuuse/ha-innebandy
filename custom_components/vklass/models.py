"""Internal data models."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, fields
from enum import StrEnum
from typing import Any


class AbsenceReportResult(StrEnum):
    """What happened when an absence was reported."""

    REPORTED = "reported"
    ALREADY_ABSENT = "already_absent"


@dataclass(frozen=True, slots=True)
class NewsSummary:
    """The news sensor's value and attributes, built once per refresh."""

    count: int
    articles: list[dict[str, Any]]
    latest_text: str

    def as_attributes(self) -> dict[str, Any]:
        return {
            "count": self.count,
            "articles": self.articles,
            "latest_text": self.latest_text,
        }


@dataclass(slots=True)
class ChildData:
    """One child: what Vklass returned, plus values derived from it.

    Raw fields are set when fetched. Derived fields are set by the summaries via apply().
    Entities only read these fields.
    """

    # From the welcome page
    id: int | None = None
    name: str = ""
    school_id: int | None = None
    caretime: str | None = None
    check: str | None = None
    food: dict[str, list[str]] = field(default_factory=dict)
    school_candidates: list[int] = field(default_factory=list)
    # Raw data from other pages
    calendar_events: list[dict[str, Any]] = field(default_factory=list)
    care_raw: dict[str, Any] = field(default_factory=dict)
    absence_reports: list[dict[str, Any]] | None = None
    # Derived from the calendar
    next_calendar_event: dict[str, Any] | None = None
    idrott_today: bool = False
    idrott_tomorrow: bool = False
    next_event: dict[str, Any] | None = None
    # Derived from the care schedule
    care_today: dict[str, Any] = field(default_factory=dict)
    care_tomorrow: dict[str, Any] = field(default_factory=dict)
    care_week: list[dict[str, Any]] = field(default_factory=list)
    care_schedule: list[dict[str, Any]] = field(default_factory=list)
    holidays: list[dict[str, Any]] = field(default_factory=list)
    pending_holidays: list[dict[str, Any]] = field(default_factory=list)
    # Derived from the menu
    menu_state: str | None = None
    menu_date: str | None = None
    menu_days: list[dict[str, Any]] = field(default_factory=list)
    # Derived from absence reports
    absences: list[dict[str, Any]] | None = None
    absences_upcoming: int | None = None
    absent_now: bool | None = None
    # Grades and courses
    grade_term: str | None = None
    grades_current: dict[str, str] = field(default_factory=dict)
    grades_history: dict[str, dict[str, str]] = field(default_factory=dict)
    merit_term: str | None = None
    merit_value: float | None = None
    merit_history: dict[str, float] = field(default_factory=dict)
    courses: list[dict[str, Any]] = field(default_factory=list)
    courses_active: int | None = None
    courses_attendance: float | None = None

    @classmethod
    def from_api(cls, raw: Mapping[str, Any]) -> ChildData:
        """Build from a child returned by the API client."""
        return cls().apply(raw)

    def apply(self, values: Mapping[str, Any]) -> ChildData:
        """Set fields from a summary. Unknown keys are a programming error."""
        unknown = set(values) - _CHILD_FIELDS
        if unknown:
            raise KeyError(f"Unknown child fields: {sorted(unknown)}")
        for key, value in values.items():
            setattr(self, key, value)
        return self


_CHILD_FIELDS = frozenset(f.name for f in fields(ChildData))


@dataclass(slots=True)
class VklassData:
    """Everything one refresh fetches. The coordinator's `data`."""

    children: dict[str, ChildData]
    news: list[dict[str, Any]]
    news_summary: NewsSummary
    scoreboard: dict[str, Any]
