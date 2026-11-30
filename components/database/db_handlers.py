"""
High-level MongoDB handlers for MP Revenue causelist data.

This module orchestrates:
  1. get_courtid()      → Fetch the numeric CourtId from courts/shared JSON.
  2. db_insertion_updation() → Deduplicate, merge arrCauselistDate, save local files,
                               insert new records, and delete old dupes.

Flow (called from main.py → runMain()):
    prepared_data → db_insertion_updation(prepared_data, dir_path, config)
"""

import json
import os

from components.database.db_operations import MongoDBConnector
from components.logger.logger import CustomLogger
from config import Config

logger = CustomLogger()
logger.configure_logger()


def _load_json_lookup(filename: str, key_field: str, filter_field: str = None) -> dict:
    """
    Load a JSON lookup file from the courts/ directory and build a mapping dict.

    The JSON files are exports of the MongoDB lookup collections — small,
    static reference data that doesn't change during scraping. Loading from
    disk is faster and avoids opening unnecessary DB connections.

    Args:
        filename:   JSON file name in courts/ dir (e.g. "tblrevCaseWiseType.json")
        key_field:  JSON key whose value becomes the dict key
        filter_field: If provided, only include entries where this field
                      matches Config.COURT_CODE (e.g. vCourt: "REMP")

    Returns:
        dict like {"निगरानी-": 1, "अपील-": 2, ...} or {} on failure
    """
    result_map = {}
    try:
        filepath = os.path.join(
            os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
            "courts", Config.COURT_CODE, filename,
        )
        with open(filepath, "r", encoding="utf-8-sig") as f:
            records = json.load(f)

        for rec in records:
            # Optional court filter
            if filter_field and rec.get(filter_field) != Config.COURT_CODE:
                continue
            val = rec.get(key_field, "")
            if isinstance(val, str):
                val = val.strip()
            if val:
                result_map[val] = rec.get("iid", 0)

        logger.info(f"Loaded {len(result_map)} entries from {filename}")
    except FileNotFoundError:
        logger.info(
            f"No {filename} for {Config.COURT_CODE} — "
            f"this court doesn't use this lookup type"
        )
    except Exception as e:
        logger.warning(f"Failed to load {filename} ({key_field}): {e}")
    return result_map


def get_courtid():
    """
    Retrieve the numeric CourtId from the JSON export of the courtID table.

    The lookup file is:  courts/tblRevenueVCourt.json

    Returns:
        int — the 'iid' value, or None if no matching court is found.
    """
    try:
        filepath = os.path.join(
            os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
            "courts", "shared", "tblRevenueVCourt.json",
        )
        with open(filepath, "r", encoding="utf-8-sig") as f:
            records = json.load(f)

        # Match by Config.COURT_CODE — the court name field varies between
        # exports, so we try common key names.
        for rec in records:
            name = (
                rec.get("vCourtVal")
                or rec.get("vCourtName")
                or ""
            )
            if name == Config.COURT_CODE:
                return rec.get("iid")

        logger.warning(
            f"No court ID found for {Config.COURT_CODE} in tblRevenueVCourt.json"
        )
        return None
    except Exception as e:
        logger.error(f"Failed to load court ID: {e}")
        return None


def get_lookup_mappings():
    """
    Load the 3 lookup mapping dicts from JSON files in courts/.

    ── Why JSON instead of MongoDB ────────────────────────────
    These are small static reference tables (districts, case types,
    appeal types). They do not change during a scrape run. Loading
    from JSON:
      ✓ eliminates 3 DB connections per run
      ✓ is faster (disk vs network round-trip)
      ✓ reduces load on the MongoDB cluster
      ✓ can be versioned alongside the code

    Returns:
        tuple of 3 dicts: (case_type_map, district_map, appeal_type_map)
        Each maps the Hindi text value to the numeric iid.
        Empty dict on error (so the caller can .get() safely with default 0).
    """
    case_type_map = _load_json_lookup(
        "tblrevCaseWiseType.json", "vCaseType", filter_field="vCourt"
    )
    district_map = _load_json_lookup(
        "tblrevdistricts.json", "vDistrict", filter_field="vCourt"
    )
    appeal_type_map = _load_json_lookup(
        "tblrevAppealType.json", "vAppealType", filter_field="vCourt"
    )
    return case_type_map, district_map, appeal_type_map


def ensure_indexes():
    """Create required indexes if they don't exist. Safe to call repeatedly."""
    if not Config.COLL_MAIN:
        logger.error("COLL_MAIN is empty — check courts/<COURT>/.env exists and COURT is set correctly")
        return
    connector = MongoDBConnector(
        uri=Config.MONGO_URI,
        database_name=Config.MONGO_DB,
        collection_name=Config.COLL_MAIN,
    )
    with connector as conn:
        existing = [idx["name"] for idx in conn.collection.list_indexes()]

        indexes = [
            ({"case_uid": 1}, {
                "unique": True,
                "name": "uq_case_uid",
                "partialFilterExpression": {
                    "case_uid": {"$type": "string", "$gt": ""}
                },
            }),
            ({"case_uid": 1, "vCauselistDate": -1},
             {"name": "idx_case_timeline"}),
            ({"court_instance_uid": 1, "vCauselistDate": 1, "vItemNoNum": 1},
             {"name": "idx_daily_display"}),
            ({"vcourt": 1, "attributes.k": 1, "attributes.v": 1},
             {"name": "idx_dynamic_attributes"}),
            ({"vcourt": 1, "AppealNo": 1, "vCauselistDate": -1},
             {"name": "idx_appeal_lookup"}),
        ]

        for keys, opts in indexes:
            name = opts["name"]
            if name not in existing:
                conn.collection.create_index(list(keys.items()), **opts)
                logger.info(f"Index created: {name}")
            else:
                logger.info(f"Index exists: {name}")


def db_insertion_updation(prepared_data, skip_upsert=False,
                           skip_mark_inactive=False):
    """
    Upsert causelist records + mark inactive sweep.

    Two modes (used together from main.py):
      - Per-batch:  skip_mark_inactive=True  → upsert only (fast)
      - End-of-date: skip_upsert=True         → mark-inactive only (one sweep)

    Default (both False): full upsert + mark-inactive (backward compatible).
    """
    if not prepared_data:
        return

    # ── 2. Connect to MongoDB ────────────────────────────────────────────
    mongodb_connector_causelist_obj = MongoDBConnector(
        uri=Config.MONGO_URI,
        database_name=Config.MONGO_DB,
        collection_name=Config.COLL_MAIN,
    )

    dedup_fields = Config.DEDUP_FIELDS

    def _make_dedup_key(rec):
        """Build a dedup key tuple from the configured field names."""
        return tuple(rec.get(f) for f in dedup_fields)

    with mongodb_connector_causelist_obj as connector:
        # ── 3. Fetch existing records by case_uid (for arrCauselistDate merge) ──
        #     Only fetch records matching the cases in this scrape — avoids
        #     loading the entire court collection into memory.
        case_uids_in_scrape = list(set(
            r["case_uid"] for r in prepared_data if r.get("case_uid")
        ))

        existing_by_case_uid = {}       # case_uid → [records]
        existing_by_appeal_no = {}      # AppealNo → [records] (QA resilience)
        legacy_by_dedup_key = {}        # dedup tuple → [records] (for pre-migration)

        if case_uids_in_scrape:
            existing_all = connector.bulk_check(
                {"case_uid": {"$in": case_uids_in_scrape}}
            )
            for record in existing_all:
                cu = record.get("case_uid", "")
                if cu:
                    existing_by_case_uid.setdefault(cu, []).append(record)
                dk = _make_dedup_key(record)
                legacy_by_dedup_key.setdefault(dk, []).append(record)

        # Also fetch legacy records that don't have UID fields yet
        # (migration: old delete+insert records pre-date this code).
        # Once all records have case_uid, this returns 0 rows instantly.
        legacy_all = connector.bulk_check({
            "vcourt": Config.COURT_CODE,
            "case_uid": {"$exists": False},
        })
        for record in legacy_all:
            dk = _make_dedup_key(record)
            legacy_by_dedup_key.setdefault(dk, []).append(record)

        # QA resilience: same AppealNo but different case_uid (QA manipulation).
        # Fetch records by AppealNo that weren't caught by the case_uid query.
        appeal_nos = list(set(
            r["AppealNo"] for r in prepared_data if r.get("AppealNo")
        ))
        if appeal_nos and case_uids_in_scrape:
            appeal_matches = connector.bulk_check({
                "vcourt": Config.COURT_CODE,
                "AppealNo": {"$in": appeal_nos},
                "case_uid": {"$nin": case_uids_in_scrape},
            })
            for record in appeal_matches:
                an = record.get("AppealNo", "")
                if an:
                    existing_by_appeal_no.setdefault(an, []).append(record)
                dk = _make_dedup_key(record)
                legacy_by_dedup_key.setdefault(dk, []).append(record)

        # ── 4. Build bulkWrite operations ───────────────────────────────────
        operations = []
        scraped_groups = {}  # (court_instance_uid, date) → run_id

        for record in prepared_data:
            ci_uid = record.get("court_instance_uid", "")
            cd_date = record.get("vCauselistDate")
            cu = record.get("case_uid", "")
            dk = _make_dedup_key(record)

            group_key = (ci_uid, cd_date)
            if group_key not in scraped_groups:
                scraped_groups[group_key] = record.get("run_id", "")

            # ── 4a. Merge arrCauselistDate from ALL dates this case was seen ─
            arr_dates = []
            if cu and cu in existing_by_case_uid:
                for ex in existing_by_case_uid[cu]:
                    for d in ex.get("arrCauselistDate", []):
                        if d not in arr_dates:
                            arr_dates.append(d)
            elif dk in legacy_by_dedup_key:
                # Legacy migration: merge dates from old record
                for ex in legacy_by_dedup_key[dk]:
                    for d in ex.get("arrCauselistDate", []):
                        if d not in arr_dates:
                            arr_dates.append(d)

            cur_date = record["vCauselistDate"]
            if cur_date not in arr_dates:
                arr_dates.append(cur_date)

            record["arrCauselistDate"] = arr_dates

            # ── 4b. Build the upsert filter ──────────────────────────────
            # One record per case (per case_uid). Every re-scrape updates.
            # QA resilience: if case_uid is new but AppealNo matches an
            # existing record (QA manipulated vcaseno etc.), UPDATE existing.
            appeal = record.get("AppealNo", "")
            if cu and cu not in existing_by_case_uid and appeal in existing_by_appeal_no:
                old_cu = existing_by_appeal_no[appeal][0].get("case_uid", cu)
                filter_dict = {"case_uid": old_cu}
            elif cu and cu not in existing_by_case_uid and dk in legacy_by_dedup_key:
                old_cu = legacy_by_dedup_key[dk][0].get("case_uid", cu)
                filter_dict = {"case_uid": old_cu}
            elif cu:
                filter_dict = {"case_uid": cu}
            else:
                filter_dict = {k: record[k] for k in dedup_fields if k in record}
                filter_dict["vCauselistDate"] = record["vCauselistDate"]

            # ── 4c. Build $set fields ────────────────────────────────────
            #     All mutable + identity fields are set every time.
            #     createdon/ecreatedon are set-only-on-insert ($setOnInsert).
            set_fields = {
                "vItemNo": record["vItemNo"],
                "AppealNo": record["AppealNo"],
                "vItemNoNum": record["vItemNoNum"],
                "latest_row_hash": record["latest_row_hash"],
                "latest_row_hash_raw": record["latest_row_hash_raw"],
                "last_seen_run_id": record["run_id"],
                "is_active_in_latest_scrape": True,
                "Applicant": record["Applicant"],
                "Respondent": record["Respondent"],
                "applicant_tokens": record["applicant_tokens"],
                "respondent_tokens": record["respondent_tokens"],
                "Appres": record["Appres"],
                "judge_bench": record["judge_bench"],
                "JudgeDetails": record["JudgeDetails"],
                "HearingLocation": record["HearingLocation"],
                "AppCounsels": record["AppCounsels"],
                "RespCounsels": record["RespCounsels"],
                "Counsels": record["Counsels"],
                "arrAdvocateDetails": record["arrAdvocateDetails"],
                "arrJudgeDetails": record["arrJudgeDetails"],
                "attributes": record["attributes"],
                "arrCauselistDate": record["arrCauselistDate"],
                "Filename": record["Filename"],
                # Identity fields (harmless to re-set on every update)
                "case_uid": record["case_uid"],
                "case_uid_raw": record["case_uid_raw"],
                "source_case_identity": record["source_case_identity"],
                "court_instance_uid": record["court_instance_uid"],
                "list_context_uid": record["list_context_uid"],
                "list_context_uid_raw": record["list_context_uid_raw"],
                "cause_listing_uid": record["cause_listing_uid"],
                "cause_listing_uid_raw": record["cause_listing_uid_raw"],
                "vCaseType": record["vCaseType"],
                "vcaseno": record["vcaseno"],
                "vCaseYear": record["vCaseYear"],
                "vappealType": record["vappealType"],
                "vcourt": record["vcourt"],
                "CourtId": record["CourtId"],
                "vCaseTypeName": record["vCaseTypeName"],
                "vCauselistDate": record["vCauselistDate"],
                "evCauselistDate": record["evCauselistDate"],
            }

            update_dict = {
                "$set": set_fields,
                "$setOnInsert": {
                    "createdon": record["createdon"],
                    "ecreatedon": record["ecreatedon"],
                    "run_id": record["run_id"],
                },
            }

            operations.append((filter_dict, update_dict))

        # ── 5. Pre-mark inactive (BEFORE upsert reactivates today's cases) ──
        #     Sets is_active=false for ALL records of this bench+date.
        #     Upsert then sets is_active=true for cases still in the list.
        #     Removed cases stay false even on same-day re-scrape.
        if not skip_mark_inactive and scraped_groups:
            for group_key, group_run_id in scraped_groups.items():
                ci_uid, cd_date = group_key
                connector.bulk_update_many(
                    {"court_instance_uid": ci_uid,
                     "vCauselistDate": cd_date,
                     "is_active_in_latest_scrape": True},
                    {"$set": {"is_active_in_latest_scrape": False}},
                )

        # ── 6. Execute all upsert operations (reactivates today's cases) ────
        successfully_upserted = False
        if operations and not skip_upsert:
            successfully_upserted = connector.bulk_upsert(operations)

    # ── Connection closed here (__exit__ fires, client.close()) ───────────
