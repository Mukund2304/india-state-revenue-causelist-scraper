"""
UID builder helpers — deterministic identity fields for case tracking.

These functions produce READ-ONLY computed fields appended to every
MongoDB document. They do NOT replace or rename any existing field.

All UIDs are deterministic (same input → same output), so re-scraping
the same data produces the same UIDs — idempotent by design.

Usage in data_preparation():
    from components.utils.uid_helpers import (
        build_court_instance_uid,
        build_source_case_identity,
        build_case_uid,
        build_latest_row_hash,
    )
    data_dict["court_instance_uid"] = build_court_instance_uid(item, courtid)
    data_dict["source_case_identity"] = build_source_case_identity(item)
    data_dict["case_uid"] = case_uid
    ...
"""

from __future__ import annotations

import hashlib
import re
from datetime import datetime

from config import Config


def _clean(value) -> str:
    """Normalise any value to an uppercase, whitespace-collapsed string."""
    if value is None:
        return ""
    value = str(value).strip()
    value = re.sub(r"\s+", " ", value)
    return value.upper()


def _sha256(raw: str) -> str:
    """SHA-256 hex digest of a pipe-delimited raw string."""
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


# ═══════════════════════════════════════════════════════════════════════════
# Public builders
# ═══════════════════════════════════════════════════════════════════════════

def build_court_instance_uid(item: dict, courtid) -> str:
    """
    Permanent court/bench identity — no numeric IDs (they can change).

    Format:  <COURT_CODE>_<HEARINGLOCATION>
    Example: "REMP_UJJAIN"   "REHR_NAIB_TEHSILDAR_BHATTU_KALAN"
    """
    location = _clean(item.get("HearingLocation", ""))
    location = location.replace(" ", "_")
    return f"{Config.COURT_CODE}_{location}".upper()


def build_source_case_identity(item: dict) -> str:
    """
    Source-system case identifier.

    Priority:
      1. vCase_id (Haryana portal Case ID — most authoritative)
      2. AppealNo / Case No (universal fallback)

    Returns "SOURCE_CASE_ID|<value>" or "CASE_NUMBER|<value>".
    All spaces stripped — ensures deterministic UIDs regardless of
    inconsistent website formatting.
    """
    # Check for Haryana-style CaseID (from crawler extras or attributes)
    case_id = item.get("vCase_id", "") or item.get("Case ID", "")
    if case_id:
        return f"SOURCE_CASE_ID|{_clean(case_id).replace(' ', '')}"

    # Fallback: case number (MP / universal)
    case_no = item.get("Case No", "") or item.get("AppealNo", "")
    return f"CASE_NUMBER|{_clean(case_no).replace(' ', '')}"


def build_case_uid(
    item: dict,
    court_instance_uid: str,
    source_case_identity: str,
) -> tuple:
    """
    Permanent case identity — same case in every listing gets the same UID.

    case_uid_raw = REVENUE|<COURT_CODE>|<court_instance_uid>|<source_case_identity>
    case_uid     = SHA256(case_uid_raw)

    Returns (case_uid, case_uid_raw).
    """
    raw = "|".join([
        "REVENUE",
        Config.COURT_CODE,
        _clean(court_instance_uid),
        source_case_identity,
    ])
    return _sha256(raw), raw


def build_latest_row_hash(item: dict) -> tuple:
    """
    Visible row content hash — detects if a row changed between runs.

    Uses the standard contract keys (the same fields data_preparation
    reads from the crawler output). These are visible on the website.

    latest_row_hash_raw = <ItemNo>|<CaseNo>|<Applicant>|<Respondent>
                          |<BenchType>|<Bench>|<HearingLocation>

    Returns (latest_row_hash, latest_row_hash_raw).
    """
    raw = "|".join([
        _clean(item.get("Item No", "")),
        _clean(item.get("Case No", "")),
        _clean(item.get("Applicant", "")),
        _clean(item.get("Respondent", "")),
        _clean(item.get("Bench Type", "")),
        _clean(item.get("Bench", "")),
        _clean(item.get("HearingLocation", "")),
    ])
    return _sha256(raw), raw


def build_run_id(court_instance_uid: str) -> str:
    """
    Scraper run identifier — which scrape run produced this record.

    Format: <COURT_CODE>_<court_instance_uid>_YYYYMMDD_HHMM
    Example: "REMP_REMP_UJJAIN_20260701_1430"
    """
    now = datetime.now()
    return (
        f"{Config.COURT_CODE}_"
        f"{_clean(court_instance_uid).replace(' ', '_')}_"
        f"{now.strftime('%Y%m%d_%H%M')}"
    ).upper()


def build_list_context_uid(court_instance_uid: str) -> tuple:
    """
    Daily cause-list context UID for a specific court instance.

    list_context_uid_raw = <court_instance_uid>|DAILY_CAUSE_LIST
    list_context_uid     = SHA256(list_context_uid_raw)

    Returns (list_context_uid, list_context_uid_raw).
    """
    raw = f"{court_instance_uid}|DAILY_CAUSE_LIST"
    return _sha256(raw), raw


def build_cause_listing_uid(case_uid: str) -> tuple:
    """
    Same as case_uid — one record per case, updated every appearance.
    cause_listing_uid = case_uid (date-independent).
    """
    return case_uid, case_uid


def build_v_item_no_num(v_item_no) -> int:
    """
    Parse vItemNo to integer for correct numeric sorting.

    The original vItemNo is a string (e.g. "1", "2", "10").
    String sorting puts "10" before "2".  This numeric form
    exists solely for index-friendly sorting in MongoDB.

    Returns int, or 0 for non-numeric / missing values.
    """
    try:
        return int(str(v_item_no).strip())
    except (ValueError, TypeError):
        return 0
