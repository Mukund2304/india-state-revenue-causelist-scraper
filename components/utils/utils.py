"""
Data preparation and file-saving utilities — court-agnostic.

Bridges raw scraped data from crawlers to MongoDB-ready documents:
  1. data_preparation()  → Transform raw scraped rows into MongoDB documents
                           by parsing AppealNo, formatting dates, generating IDs.
  2. save_file()         → Persist the prepared data to local JSON + CSV files
                           (grouped by source filename).
"""

from collections import defaultdict
from datetime import datetime
import json
import os

import re
import unicodedata

import pandas as pd
from components.utils.common import (
    CustomJSONEncoder,
    format_date,
)
from components.logger.logger import CustomLogger
from config import Config

logger = CustomLogger()

# ── Party name tokenization ──────────────────────────────────────────────

STOP_WORDS = {
    "m", "s", "ms", "messrs",
    "co", "company",
    "pvt", "private",
    "ltd", "limited",
    "llp", "inc", "corp", "corporation",
    "and", "or", "the", "of",
    "through", "thr", "by",
    "proprietor", "prop",
    "director", "directors",
    "represented", "rep",
    "anr", "ors",
    "mr", "mrs", "miss", "master", "mx",
    "dr", "prof", "professor",
    "shri", "shree", "sri", "shrimati", "smt",
    "kumari","kumar","etc",'etc.', "km", "ku",
    "late",
    "adv", "advocate",
    "engg",
}


def _normalize_text(value):
    if value is None:
        return ""
    text = str(value).lower()
    text = unicodedata.normalize("NFKD", text)
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = re.sub(r"\bm/s\.?(?=\s|$)", " ", text, flags=re.I)
    text = re.sub(r"\bpvt\.?(?=\s|$)", " private ", text, flags=re.I)
    text = re.sub(r"\bltd\.?(?=\s|$)", " limited ", text, flags=re.I)
    text = re.sub(r"\bco\.?(?=\s|$)", " company ", text, flags=re.I)
    text = text.replace(" & ", " and ")
    text = re.sub(r"[^a-z0-9ऀ-ॿ઀-૿]+", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _make_tokens(value):
    norm = _normalize_text(value)
    if not norm:
        return []
    tokens = []
    for x in norm.split(" "):
        x = x.strip()
        if len(x) <= 1:
            continue
        if x in STOP_WORDS:
            continue
        tokens.append(x)
    return list(dict.fromkeys(tokens))


def data_preparation(all_data, courtid,
                     case_type_map=None, district_map=None, appeal_type_map=None):
    """
    Transform raw scraped records into MongoDB-ready documents.

    ── What this function does per record ─────────────────────
    1. Extracts "Case No" (AppealNo) and parses it into components
       (vCaseType, vcaseno, vCaseYear, vDistrict, vappealType).
    2. Derives vCaseTypeName by stripping the trailing dash from vCaseType.
    3. Looks up numeric IDs from the 3 mapping dicts:
         CaseTypeId   ← case_type_map[vCaseType]
         DistrictId   ← district_map[vDistrict]
         AppealTypeId ← appeal_type_map[vAppealType]
    4. Formats hearing dates into datetime + epoch timestamp.
    5. Maps scraped column names to the MongoDB schema field names.
    6. Builds the Applicant VS Respondent "Appres" string.

    ── Schema mapping (scraped columns → MongoDB fields) ──────
    | Scraped HTML Column | MongoDB Field      | Notes                |
    |---------------------|--------------------|----------------------|
    | Item No             | vItemNo            | string               |
    | Case No             | AppealNo           | full raw string      |
    |                     | vCaseType          | parsed from AppealNo |
    |                     | vcaseno            | parsed from AppealNo |
    |                     | vCaseYear          | parsed from AppealNo |
    |                     | vDistrict          | parsed from AppealNo |
    |                     | vappealType        | parsed from AppealNo |
    |                     | vCaseTypeName      | vCaseType minus trailing dash |
    |                     | CaseTypeId         | from tblrevCaseWiseType |
    |                     | DistrictId         | from tblrevdistricts   |
    |                     | AppealTypeId       | from tblrevAppealType  |
    | HearingDate         | vCauselistDate     | parsed to datetime   |
    | HearingDate         | evCauselistDate    | epoch timestamp      |
    | Applicant           | Applicant          | raw string           |
    | Respondent          | Respondent         | raw string           |
    | Bench Type          | judge_bench        | raw string           |
    | Bench               | JudgeDetails       | raw string           |
    | HearingLocation     | HearingLocation    | raw string           |
    | file_name           | Filename           | source HTML filename |

    Args:
        all_data: List of dicts from retrieve_district_court_data().
        courtid: Integer CourtId fetched from MongoDB by get_courtid().
        case_type_map: Dict {vCaseType: iid} from tblrevCaseWiseType.
        district_map: Dict {vDistrict: iid} from tblrevdistricts.
        appeal_type_map: Dict {vAppealType: iid} from tblrevAppealType.

    Returns:
        List of dicts ready for MongoDB insertion + save_file().
    """
    # Default to empty dicts so .get() returns None → default 0
    if case_type_map is None:
        case_type_map = {}
    if district_map is None:
        district_map = {}
    if appeal_type_map is None:
        appeal_type_map = {}

    prepared_data = []

    for item in all_data:
        # ── 1. Timestamps for the createdon / ecreatedon fields ──────────
        created_on = datetime.now()
        e_created_on = int(created_on.timestamp())

        # ── 2. Read pre-parsed fields from crawler (each crawler parses its own format) ──
        case_number = str(item.get("Case No", "")).strip()
        v_case_type = str(item.get("vCaseType", ""))
        v_district = str(item.get("vDistrict", ""))
        v_appeal_type = str(item.get("vappealType", ""))

        # ── 3. Look up real numeric IDs from the 3 mapping collections ──

        case_type_id = case_type_map.get(v_case_type, 0)
        district_id = district_map.get(v_district, 0)
        appeal_type_id = appeal_type_map.get(v_appeal_type, 0)

        if v_case_type and case_type_id == 0:
            logger.warning(
                f"vCaseType '{v_case_type}' not found in lookup table"
            )
        if v_district and district_id == 0:
            logger.warning(
                f"vDistrict '{v_district}' not found in lookup table"
            )
        if v_appeal_type and appeal_type_id == 0:
            logger.warning(
                f"vAppealType '{v_appeal_type}' not found in lookup table"
            )

        # ── 4. Extract judge / bench details ─────────────────────────────
        judge_bench = item.get("Bench Type", "")
        judge_details = item.get("Bench", "")

        # ═══════════════════════════════════════════════════════════════
        # 5a. Build attributes array from crawler's extra fields
        # ───────────────────────────────────────────────────────────
        # Every court has different dropdowns. MP has 1, Haryana has
        # 3 (District + Court + CaseID), Rajasthan has 4, tomorrow
        # some state may have 7. Instead of adding a new top-level
        # field every time (which requires shared-code changes + QA
        # retesting of all existing courts), we store ALL extra fields
        # in a single "attributes" array. One schema, 30 states.
        #
        # Each attribute = {k, v} — v always cast to string
        #
        # Contract keys (already handled below) are NOT duplicated
        # in the attributes array.
        # ═══════════════════════════════════════════════════════════

        _CONTRACT_KEYS = {
            "Item No", "Case No", "Applicant", "Respondent",
            "HearingDate", "Bench Type", "Bench", "HearingLocation",
            "file_name",
        }

        attributes = []
        for _k, _v in item.items():
            if _k in _CONTRACT_KEYS:
                continue
            attributes.append({"k": _k, "v": str(_v)})

        # State-varying parsed fields → attributes (same structure all states)
        attributes.append({"k": "vDistrict",    "v": str(v_district)})
        attributes.append({"k": "CaseTypeId",   "v": str(case_type_id)})
        attributes.append({"k": "DistrictId",   "v": str(district_id)})
        attributes.append({"k": "AppealTypeId", "v": str(appeal_type_id)})

        # ── 5b. Build the document ──────────────────────────────────────
        app_str = item.get("Applicant", "")
        resp_str = item.get("Respondent", "")

        data_dict = {
            # ── Identifier fields ────────────────────────────────────────
            "vItemNo": str(item.get("Item No", "")),
            "AppealNo": case_number,

            # ── Case components (parsed by crawler) ──────────────────────
            "vCaseType": v_case_type,
            "vcaseno": str(item.get("vcaseno", "")),
            "vCaseYear": int(item.get("vCaseYear", 0)),
            "vappealType": v_appeal_type,

            # ── Date fields ──────────────────────────────────────────────
            "vCauselistDate": format_date(item.get("HearingDate", "")),
            "evCauselistDate": int(format_date(item.get("HearingDate", "")).timestamp()) if format_date(item.get("HearingDate", "")) else 0,
            "createdon": created_on,
            "ecreatedon": e_created_on,

            # ── Party fields ─────────────────────────────────────────────
            "Applicant": app_str,
            "Respondent": resp_str,
            "Appres": "",  # filled below by extract_appres()
            "applicant_tokens": _make_tokens(app_str),
            "respondent_tokens": _make_tokens(resp_str),

            # ── Court identification ─────────────────────────────────────
            "vcourt": Config.COURT_CODE,
            "CourtId": courtid,
            "Filename": item.get("file_name", ""),
            "arrCauselistDate": [],

            # ── Judge / Bench details ────────────────────────────────────
            "judge_bench": judge_bench,
            "JudgeDetails": judge_details,
            "HearingLocation": item.get("HearingLocation", ""),

            # ── Cross-reference fields ───────────────────────────────────
            "AppCounsels": str(item.get("AppCounsels", "")),
            "RespCounsels": str(item.get("RespCounsels", "")),
            "Counsels": "",  # filled below
            "arrAdvocateDetails": [adv.strip()] if (adv := str(item.get("Advocate", "")).strip()) else [],
            "arrJudgeDetails": [judge_details.strip()] if judge_details.strip() else [],
            "vCaseTypeName": v_case_type.rstrip("-"),

            # ── Dynamic state-specific attributes ────────────────────────
            "attributes": attributes,
        }

        # ── 6. Computed UID fields (deterministic identity + tracking) ──
        #     Added on top of existing fields — nothing is renamed or
        #     replaced.  Same input always produces the same UID.
        from components.utils.uid_helpers import (
            build_court_instance_uid,
            build_source_case_identity,
            build_case_uid,
            build_latest_row_hash,
            build_run_id,
            build_list_context_uid,
            build_cause_listing_uid,
            build_v_item_no_num,
        )
        court_inst_uid = build_court_instance_uid(item, courtid)
        src_identity = build_source_case_identity(item)
        case_uid, case_uid_raw = build_case_uid(item, court_inst_uid, src_identity)
        row_hash, row_hash_raw = build_latest_row_hash(item)
        run_id = build_run_id(court_inst_uid)
        list_ctx_uid, list_ctx_uid_raw = build_list_context_uid(court_inst_uid)
        cause_list_uid, cause_list_uid_raw = build_cause_listing_uid(case_uid)
        v_item_no_num = build_v_item_no_num(data_dict["vItemNo"])

        data_dict["court_instance_uid"] = court_inst_uid
        data_dict["source_case_identity"] = src_identity
        data_dict["case_uid"] = case_uid
        data_dict["case_uid_raw"] = case_uid_raw
        data_dict["latest_row_hash"] = row_hash
        data_dict["latest_row_hash_raw"] = row_hash_raw
        data_dict["run_id"] = run_id
        data_dict["list_context_uid"] = list_ctx_uid
        data_dict["list_context_uid_raw"] = list_ctx_uid_raw
        data_dict["cause_listing_uid"] = cause_list_uid
        data_dict["cause_listing_uid_raw"] = cause_list_uid_raw
        data_dict["vItemNoNum"] = v_item_no_num
        data_dict["last_seen_run_id"] = run_id
        data_dict["is_active_in_latest_scrape"] = True

        # ── 7. Build the "Appres" = "Applicant VS Respondent" string ─────
        from components.utils.common import extract_appres
        extract_appres(app_str, resp_str, data_dict)

        # Concatenate AppCounsels + RespCounsels → Counsels
        ac = data_dict.get("AppCounsels", "")
        rc = data_dict.get("RespCounsels", "")
        if ac and rc:
            data_dict["Counsels"] = f"{ac}, {rc}"
        elif ac:
            data_dict["Counsels"] = ac
        elif rc:
            data_dict["Counsels"] = rc

        prepared_data.append(data_dict)

    return prepared_data


def save_file(causelist_date_dir, prepared_data):
    """
    Save prepared data to disk as JSON and CSV files, one per source HTML file.

    ── Why group by Filename? ────────────────────────────────
    The scraper may fetch data from multiple HTML pages for a single date
    (e.g. different case types). Grouping by Filename keeps the output
    organized and traceable back to the source.

    ── Output files ──────────────────────────────────────────
    For each unique Filename value in the data:
      - <causelist_date_dir>/<filename>.json   → pretty-printed JSON array
      - <causelist_date_dir>/<filename>.csv    → tabular CSV (via pandas DataFrame)

    Args:
        causelist_date_dir: Directory path (e.g. "save/16.06.2026").
        prepared_data: List of prepared record dicts from data_preparation().
    """
    # ── 1. Group records by their source HTML filename ───────────────────
    grouped_data = defaultdict(list)
    for data in prepared_data:
        grouped_data[data["Filename"]].append(data)

    # ── 2. Write one JSON + CSV file per group ───────────────────────────
    for filename, records in grouped_data.items():
        # Strip the extension to get the base name for json/csv
        base = os.path.splitext(os.path.basename(filename))[0]

        subdir = os.path.dirname(filename)
        out_dir = os.path.join(Config.DATA_DIR, subdir) if subdir else Config.DATA_DIR
        os.makedirs(out_dir, exist_ok=True)
        file_path = os.path.join(out_dir, base)

        # ── JSON output ──────────────────────────────────────────────────
        json_file_path = f"{file_path}.json"
        with open(json_file_path, "w", encoding="utf-8") as json_file:
            json.dump(
                records,
                json_file,
                indent=4,
                ensure_ascii=False,         # preserve Hindi/Devanagari text
                cls=CustomJSONEncoder       # handle datetime serialization
            )

        # ── CSV output ───────────────────────────────────────────────────
        #     Written as UTF-16 (Little Endian) with tab separator.
        #     UTF-16 guarantees a BOM at byte 0, which Microsoft Excel
        #     detects natively — so Hindi/Devanagari text renders correctly.
        #     Tab separator avoids comma-in-data issues with Hindi text.
        #     utf-8-sig was tried first but Excel still garbled the text.
        #     newline="" prevents extra \r\n that pandas adds on Windows.
        df = pd.DataFrame(records)
        csv_file_path = f"{file_path}.csv"
        with open(csv_file_path, "w", encoding="utf-16", newline="") as csv_file:
            df.to_csv(csv_file, index=False, sep="\t")
