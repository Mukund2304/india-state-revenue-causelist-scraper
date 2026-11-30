"""
Jammu & Kashmir Revenue Court crawler — https://rccms.jk.gov.in/

Implements `retrieve_district_court_data(date, date1, dir_path)` — the
standard contract used by main.py for all courts.

┌─ Workflow ───────────────────────────────────────────────────────────────┐
│ 1. Load court mapping from Rev_JK_Dist_Court_Mapping.json                │
│ 2. For each court, GET CaseDetails_Grid.aspx?ccode=...&hdate=...         │
│ 3. Parse HTML → locate #ctl00_ContentPlaceHolder1_GridView1 table        │
│ 4. Map columns to contract format → yield list of dicts                  │
└──────────────────────────────────────────────────────────────────────────┘

The JK portal is a simple GET-based ASP.NET page — no postback chain,
no SSRS/MHT complexity. Each court's data is retrieved via a single
HTTP GET with query parameters ccode (court code) and hdate (hearing date).
"""

from __future__ import annotations

import json
import os
import re
import time
from typing import Dict, List

import requests
from bs4 import BeautifulSoup

from components.logger.logger import CustomLogger
from config import Config

logger = CustomLogger()


# ═══════════════════════════════════════════════════════════════════════════
# Constants
# ═══════════════════════════════════════════════════════════════════════════

BASE_URL = "https://rccms.jk.gov.in/"
GRID_URL = "https://rccms.jk.gov.in/rccmsreports/CaseDetails_Grid.aspx"

# The data table lives inside this ASP.NET container
TABLE_SELECTOR = "#ctl00_ContentPlaceHolder1_GridView1"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/149.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://rccms.jk.gov.in/",
}


# ═══════════════════════════════════════════════════════════════════════════
# HTTP session helpers
# ═══════════════════════════════════════════════════════════════════════════

def _make_session() -> requests.Session:
    """Create a requests Session with retry support."""
    s = requests.Session()
    s.headers.update(HEADERS)
    s.trust_env = True
    return s


def _clean_text(text: str) -> str:
    """Normalise whitespace: nbsp → space, collapse multiple spaces, strip."""
    text = text.replace("\xa0", " ")
    text = re.sub(r"\s+", " ", text)
    return text.strip()


# ═══════════════════════════════════════════════════════════════════════════
# Load district-court mapping (shared across all calls)
# ═══════════════════════════════════════════════════════════════════════════

def _load_court_mapping() -> List[Dict]:
    """Load Rev_JK_Dist_Court_Mapping.json from the courts/ directory.

    Returns a list of objects, each with:
        vDistrict     → district identifier
        vCourtCode    → court code (used as ccode query param)
        vDistrictName → human-readable district name
        vCourtName    → human-readable court name
    """
    mapping_path = os.path.join(
        os.path.dirname(__file__), "Rev_JK_Dist_Court_Mapping.json"
    )
    with open(mapping_path, "r", encoding="utf-8") as f:
        return json.load(f)


# ═══════════════════════════════════════════════════════════════════════════
# JK case number parser
# ═══════════════════════════════════════════════════════════════════════════

def _parse_jk_case_no(raw: str) -> dict:
    """Parse JK revenue case ID into structured components.

    JK CaseID formats observed:
      - Plain number: "12345"
      - Slash-separated: "type/no/year"  or  "no/year"

    Returns {"vCaseType": "", "vcaseno": "", "vCaseYear": 0}
    """
    result = {"vCaseType": "", "vcaseno": "", "vCaseYear": 0}
    if not raw:
        return result

    raw = re.sub(r"\s*/\s*", "/", raw)
    raw = re.sub(r"\s+", " ", raw).strip()
    parts = [p.strip() for p in raw.split("/") if p.strip()]

    if not parts:
        result["vcaseno"] = raw
        return result

    # Last part is often the year
    try:
        result["vCaseYear"] = int(parts[-1])
    except ValueError:
        pass

    if len(parts) >= 3:
        result["vCaseType"] = parts[0]
        result["vcaseno"] = "/".join(parts[1:-1])
    elif len(parts) == 2:
        result["vcaseno"] = parts[0]
    else:
        result["vcaseno"] = parts[0]

    return result


# ═══════════════════════════════════════════════════════════════════════════
# HTML table extraction
# ═══════════════════════════════════════════════════════════════════════════

def _extract_table_rows(html_text: str) -> tuple:
    """Locate the GridView1 table and return (header_labels, data_rows, table_html).

    The JK portal renders a standard ASP.NET GridView with <th> header
    cells and <tr>/<td> data rows. The header row has class "thead-dark".

    Returns:
        (header_labels: List[str], data_rows: List[List[str]], table_html: str)
    """
    soup = BeautifulSoup(html_text, "html.parser")
    table = soup.select_one(TABLE_SELECTOR)
    if table is None:
        raise ValueError(
            f"Could not find table at selector: {TABLE_SELECTOR}"
        )
    table_html = str(table)

    # ── Extract header from <th> cells ──────────────────────────────────
    header: List[str] = []
    thead_row = table.find("tr", class_="thead-dark")
    if thead_row:
        for th in thead_row.find_all("th"):
            header.append(_clean_text(th.get_text(" ", strip=True)))

    if not header:
        raise ValueError("No header row found in GridView1 table")

    # ── Extract data rows from <tr> with <td> cells ─────────────────────
    data_rows: List[List[str]] = []
    header_col_count = len(header)
    for tr in table.find_all("tr"):
        # Skip header row(s) — those with <th> or thead-dark class
        if tr.find("th") or "thead-dark" in tr.get("class", []):
            continue
        cells = tr.find_all("td")
        if not cells:
            continue

        # Skip pagination/footer rows: single <td colspan=N> spanning
        # all columns, or row containing nested <table> (pager control)
        if len(cells) == 1:
            td = cells[0]
            if td.get("colspan") or td.find("table"):
                continue

        # Skip rows where cell count doesn't match header (malformed /
        # pagination rows may have fewer cells due to colspan)
        if len(cells) != header_col_count:
            continue

        row = [_clean_text(cell.get_text(" ", strip=True)) for cell in cells]
        # Skip completely empty rows
        if not any(row):
            continue
        data_rows.append(row)

    if not data_rows:
        raise ValueError("No data rows found in GridView1 table")

    return header, data_rows, table_html


# ═══════════════════════════════════════════════════════════════════════════
# PUBLIC API — Contract function
# ═══════════════════════════════════════════════════════════════════════════

def retrieve_district_court_data(
    date: str,
    date1: str,
    CAUSELIST_DATE_DIRECTORY_PATH: str,
) -> list:
    """
    Scrape JK Revenue Court cause list for a given date.

    Iterates over ALL district-court pairs from Rev_JK_Dist_Court_Mapping.json.
    Called once per date by main.py; internally loops over every court.

    Args:
        date:     "DD/MM/YYYY" — sent as hdate query parameter
        date1:    "DD.MM.YYYY" — used for local folder / file naming
        CAUSELIST_DATE_DIRECTORY_PATH: absolute path to save/<date>/

    Yields:
        list[dict] — one batch per court, yielded immediately after parse.
        Main.py processes each batch before the next court is scraped.
    """
    court_mapping = _load_court_mapping()
    year = date1.split(".")[-1]
    total_yielded = 0
    total_batches = 0

    logger.info(
        f"JK: date={date}  courts to scrape: {len(court_mapping)}"
    )

    for entry in court_mapping:
        court_code = str(entry["vCourtCode"])
        district_name = entry.get("vDistrictName", "")
        court_name_map = entry.get("vCourtName", "")
        district_code = str(entry.get("vDistrict", ""))

        logger.info(
            f"  ── district={district_code} ({district_name})  "
            f"court={court_code} ({court_name_map}) ──"
        )

        try:
            # ── 1. Build URL and fetch page ────────────────────────────
            params = {"ccode": court_code, "hdate": date}
            session = _make_session()

            r = session.get(
                GRID_URL, params=params, timeout=120, verify=True
            )
            r.raise_for_status()
            html_text = r.text
            session.close()

            # ── 2. Parse table ─────────────────────────────────────────
            try:
                header, rows, table_html = _extract_table_rows(html_text)
            except ValueError:
                logger.info(
                    f"No cases for d={district_code} ({district_name}) "
                    f"c={court_code} ({court_name_map}) on {date}"
                )
                continue

            logger.info(
                f"  Rows: {len(rows)}  Court: {court_name_map}"
            )

            # ── 3. Build header → index map ────────────────────────────
            col_map = {}
            for i, h in enumerate(header):
                col_map[h] = i

            def _cell(key: str, row: list) -> str:
                """Fetch a cell by header label, with fallbacks."""
                idx = col_map.get(key, -1)
                return row[idx] if 0 <= idx < len(row) else ""

            # ── 4. Save source HTML ────────────────────────────────────
            safe_district = re.sub(r"[^\w\-_]", "_", district_name)
            safe_court = re.sub(r"[^\w\-_]", "_", court_name_map)
            district_subdir = f"{safe_district}_{district_code}"
            court_subdir = f"{safe_court}_{court_code}"
            html_filename = (
                f"{date1}_{Config.COURT_CODE}"
                f"_{district_code}_{court_code}.html"
            )
            file_name = os.path.join(
                Config.COURT_CODE, year, date1,
                district_subdir, court_subdir, html_filename,
            )
            html_subdir = os.path.join(Config.DATA_DIR, os.path.dirname(file_name))
            os.makedirs(html_subdir, exist_ok=True)
            html_path = os.path.join(html_subdir, html_filename)
            file_name = file_name.replace(os.sep, "/")  # normalize for MongoDB/JSON
            with open(html_path, "w", encoding="utf-8") as f:
                f.write(table_html)
            logger.info(f"Table HTML saved: {html_path} ({len(table_html):,} chars)")

            time.sleep(Config.REQUEST_SLEEP_TIME)

            # ── 5. Map columns → contract format ───────────────────────
            # HearingLocation: prefer the Court Name from the table row
            # (it's the actual court that heard the case), fall back to
            # the court name from the mapping file.
            court_rows = []
            for row in rows:
                raw_case_no = _cell("CaseID", row)
                parsed = _parse_jk_case_no(raw_case_no)

                # Advocate columns
                pet_adv = _cell("PetAdvName", row)
                res_adv = _cell("ResAdvName", row)
                advocate = f"{pet_adv}, {res_adv}".strip(", ")

                # Hearing location from table, fall back to mapping name
                table_court = _cell("Court Name", row)
                hearing_location = table_court if table_court else court_name_map

                court_rows.append({
                    # ── Required contract fields ──────────────────────
                    "Item No":          _cell("SLNo", row),
                    "Case No":          raw_case_no,
                    "vCaseType":        parsed["vCaseType"],
                    "vcaseno":          parsed["vcaseno"],
                    "vCaseYear":        parsed["vCaseYear"],
                    "Applicant":        _cell("PetName", row),
                    "Respondent":       _cell("ResName", row),
                    "HearingDate":      date,
                    "Bench Type":       "",
                    "Bench":            "",
                    "HearingLocation":  hearing_location,
                    "file_name":        file_name,

                    # ── Extra fields → attributes[] ───────────────────
                    "Ack No":           _cell("Ack No", row),
                    "AppCounsels":      pet_adv,
                    "RespCounsels":     res_adv,
                    "Advocate":         advocate,
                    "PetAddr":          _cell("PetAddr", row),
                    "ResAddr":          _cell("ResAddr", row),
                    "vDistrict":        str(district_name),
                    "DistrictCode":     str(district_code),
                    "CourtCode":        str(court_code),
                })

            yield court_rows
            total_yielded += len(court_rows)
            total_batches += 1

        except Exception as e:
            logger.error(
                f"Error scraping d={district_code} c={court_code} "
                f"date={date}: {e}"
            )
            continue

    logger.info(
        f"JK: {total_yielded} records across {total_batches} courts for date {date}"
    )
