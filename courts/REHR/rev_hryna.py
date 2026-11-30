"""
Haryana Revenue Court crawler — https://hryrevenuecourts.gov.in/

Implements `retrieve_district_court_data(date, date1, dir_path)` — the
standard contract used by main.py for all courts.

┌─ Workflow ───────────────────────────────────────────────────────────────┐
│ 1. Navigate ASP.NET form (district postback → court postback → submit)  │
│ 2. Fire SSRS ReportViewer async AJAX postback                           │
│ 3. Build MHTML export URL from AXD tokens                               │
│ 4. Download .mht file                                                   │
│ 5. Parse MHT → extract HTML body → find SSRS data-grid table            │
│ 6. Map columns to contract format → return list of dicts                │
│                                                                          │
│ MHT is used because HTML truncates records across SSRS overflow pages.  │
└──────────────────────────────────────────────────────────────────────────┘
"""

from __future__ import annotations

import html as html_mod
import json
import os
import re
import time
from email import policy
from email.parser import BytesParser
from typing import Dict, List, Optional, Tuple
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

import requests
from bs4 import BeautifulSoup
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from components.logger.logger import CustomLogger
from config import Config

logger = CustomLogger()


# ═══════════════════════════════════════════════════════════════════════════
# Constants
# ═══════════════════════════════════════════════════════════════════════════

BASE_URL = "https://hryrevenuecourts.gov.in/"
FORM_URL = urljoin(BASE_URL, "frmPublicCauseList.aspx")       # ASP.NET form page
REPORT_URL = urljoin(BASE_URL, "repPublicCauselist.aspx")     # SSRS ReportViewer page

DISTRICT_FIELD = "ctl00$ContentPlaceHolder1$ddlDistrict"
COURT_FIELD   = "ctl00$ContentPlaceHolder1$ddlCourt"
DATE_FIELD    = "ctl00$ContentPlaceHolder1$txtDate"
SUBMIT_FIELD  = "ctl00$ContentPlaceHolder1$btnSubmit"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/149.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Origin": BASE_URL.rstrip("/"),
    "Referer": FORM_URL,
    "Content-Type": "application/x-www-form-urlencoded",
}


# ═══════════════════════════════════════════════════════════════════════════
# HTTP session helpers
# ═══════════════════════════════════════════════════════════════════════════

def _make_session() -> requests.Session:
    """Create a requests Session with 3-retry backoff + status-based retry."""
    s = requests.Session()
    s.headers.update(HEADERS)
    s.trust_env = True
    retry = Retry(
        total=3, connect=3, read=3, backoff_factor=2,
        status_forcelist=[408, 429, 500, 502, 503, 504],
        allowed_methods=["GET", "POST"], raise_on_status=False,
    )
    adapter = HTTPAdapter(max_retries=retry)
    s.mount("https://", adapter)
    s.mount("http://", adapter)
    return s


def _get_hidden_fields(soup: BeautifulSoup) -> Dict[str, str]:
    """Extract ALL hidden input fields from an ASP.NET form page.

    ASP.NET requires __VIEWSTATE, __EVENTVALIDATION, etc. to be
    echoed back on every POST. Missing any one → 500 error.
    """
    payload: Dict[str, str] = {}
    for inp in soup.select("input[type=hidden][name]"):
        payload[inp["name"]] = inp.get("value", "")
    payload.setdefault("__EVENTTARGET", "")
    payload.setdefault("__EVENTARGUMENT", "")
    payload.setdefault("__LASTFOCUS", "")
    return payload


def _clean_text(text: str) -> str:
    """Normalise whitespace: nbsp → space, collapse multiple spaces, strip."""
    text = text.replace("\xa0", " ")
    text = re.sub(r"\s+", " ", text)
    return text.strip()


# ═══════════════════════════════════════════════════════════════════════════
# Phase 1 — ASP.NET form navigation
# ═══════════════════════════════════════════════════════════════════════════
# The portal uses cascading dropdowns: selecting a district triggers a
# postback that populates the court dropdown. We must replicate that
# sequence exactly: GET form → POST district → POST district+court+date.

def _submit_causelist_form(
    session: requests.Session,
    district_code: str,
    court_code: str,
    cause_date: str,
) -> str:
    """Submit the cause-list search form via 3 sequential HTTP calls.

    Returns the HTML of the page landed on after submit (ReportViewer).
    """

    # Step 1 — GET the form page (captures __VIEWSTATE + hidden fields)
    r = session.get(FORM_URL, timeout=90)
    r.raise_for_status()
    soup = BeautifulSoup(r.text, "html.parser")

    # Step 2 — POST the district code (ASP.NET postback populates courts)
    payload = _get_hidden_fields(soup)
    payload["__EVENTTARGET"] = DISTRICT_FIELD
    payload["__EVENTARGUMENT"] = ""
    payload[DISTRICT_FIELD] = district_code
    payload[COURT_FIELD] = "0"

    r2 = session.post(FORM_URL, data=payload, timeout=90)
    r2.raise_for_status()
    soup2 = BeautifulSoup(r2.text, "html.parser")

    # Step 3 — POST district + court + date + Submit
    payload = _get_hidden_fields(soup2)
    payload["__EVENTTARGET"] = ""
    payload["__EVENTARGUMENT"] = ""
    payload[DISTRICT_FIELD] = district_code
    payload[COURT_FIELD] = court_code
    payload[DATE_FIELD] = cause_date
    payload[SUBMIT_FIELD] = "Submit"

    r3 = session.post(FORM_URL, data=payload, timeout=120, allow_redirects=True)
    r3.raise_for_status()
    logger.info(f"Form submitted → {r3.url}")
    return r3.text


# ═══════════════════════════════════════════════════════════════════════════
# Phase 2 — SSRS ReportViewer async initialisation
# ═══════════════════════════════════════════════════════════════════════════
# The ReportViewer loads report data via an async __doPostBack AJAX call.
# Export URL tokens (ReportSession, ControlID) are split across the
# initial page HTML and the AJAX response — we concatenate both.

def _init_reportviewer(session: requests.Session) -> str:
    """Fire the SSRS ReportViewer async postback.

    Returns combined HTML (initial page + AJAX response) because export
    tokens are distributed across both.
    """
    r = session.get(REPORT_URL, timeout=90)
    r.raise_for_status()
    soup = BeautifulSoup(r.text, "html.parser")

    payload = _get_hidden_fields(soup)
    payload.update({
        "ScriptManager1":
            "ScriptManager1|ReportViewer1$ctl10$Reserved_AsyncLoadTarget",
        "__EVENTTARGET": "ReportViewer1$ctl10$Reserved_AsyncLoadTarget",
        "__EVENTARGUMENT": "",
        "ReportViewer1$ctl03$ctl00": "",
        "ReportViewer1$ctl03$ctl01": "",
        "ReportViewer1$ctl11": "ltr",
        "ReportViewer1$ctl12": "standards",
        "ReportViewer1$AsyncWait$HiddenCancelField": "False",
        "ReportViewer1$ToggleParam$store": "",
        "ReportViewer1$ToggleParam$collapse": "false",
        "ReportViewer1$ctl06$ctl00$CurrentPage": "",
        "ReportViewer1$ctl06$ctl03$ctl00": "",
        "ReportViewer1$ctl09$ClientClickedId": "",
        "ReportViewer1$ctl08$store": "",
        "ReportViewer1$ctl08$collapse": "false",
        "ReportViewer1$ctl10$VisibilityState$ctl00": "None",
        "ReportViewer1$ctl10$ScrollPosition": "",
        "ReportViewer1$ctl10$ReportControl$ctl02": "",
        "ReportViewer1$ctl10$ReportControl$ctl03": "",
        "ReportViewer1$ctl10$ReportControl$ctl04": "100",
        "__ASYNCPOST": "true",
    })

    ajax_headers = HEADERS.copy()
    ajax_headers.update({
        "Referer": REPORT_URL,
        "X-MicrosoftAjax": "Delta=true",
        "X-Requested-With": "XMLHttpRequest",
        "Accept": "*/*",
    })

    r2 = session.post(REPORT_URL, headers=ajax_headers, data=payload, timeout=120)
    r2.raise_for_status()
    return r.text + "\n" + r2.text


# ═══════════════════════════════════════════════════════════════════════════
# Phase 3 — MHT export URL resolution
# ═══════════════════════════════════════════════════════════════════════════
# The report data is accessed via an export URL pointing at
# Reserved.ReportViewerWebControl.axd with session tokens.
#
# Two strategies:
#   1. Find an existing AXD URL and rewrite its Format= param to "MHTML"
#   2. Build from ReportSession + ControlID parameters (fallback)

def _clean_report_text(text: str) -> str:
    """Clean HTML entities and JSON escape sequences from report text."""
    text = html_mod.unescape(text)
    text = text.replace("\\u0026", "&")
    text = text.replace("\\/", "/")
    text = text.replace("&amp;", "&")
    return text


def _extract_axd_urls(text: str) -> List[str]:
    """Find all Reserved.ReportViewerWebControl.axd URLs in the text."""
    text = _clean_report_text(text)
    urls: List[str] = []
    seen: set = set()
    for pat in [
        r'Reserved\.ReportViewerWebControl\.axd\?[^"\'<>\\ ]+',
        r'/Reserved\.ReportViewerWebControl\.axd\?[^"\'<>\\ ]+',
    ]:
        for m in re.findall(pat, text):
            u = urljoin(BASE_URL, m)
            if u not in seen:
                seen.add(u)
                urls.append(u)
    return urls


def _find_param(text: str, param_name: str) -> Optional[str]:
    """Extract a query parameter value from report text.

    Tries multiple formats: URL query, JSON key, JS variable.
    """
    text = _clean_report_text(text)
    for pat in [
        rf"{param_name}=([^&\"'<>|\\ ]+)",
        rf"{param_name}%3d([^%&\"'<>|\\ ]+)",
        rf'"{param_name}"\s*:\s*"([^"]+)"',
        rf"'{param_name}'\s*:\s*'([^']+)'",
    ]:
        m = re.search(pat, text, flags=re.IGNORECASE)
        if m:
            return m.group(1)
    return None


def _build_export_url_from_axd(axd_url: str, fmt: str = "MHTML") -> str:
    """Rewrite an existing AXD URL to request Format=MHTML export."""
    url = _clean_report_text(axd_url).strip().rstrip(");").rstrip("|")
    parts = urlsplit(url)
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    query["OpType"] = "Export"
    query["Format"] = fmt
    query.setdefault("FileName", "rptCauseList")
    query.setdefault("ContentDisposition", "OnlyHtmlInline")
    return urlunsplit((parts.scheme, parts.netloc, parts.path,
                        urlencode(query), ""))


def _build_export_url_from_params(text: str) -> Optional[str]:
    """Fallback: build export URL from ReportSession + ControlID."""
    report_session = _find_param(text, "ReportSession")
    control_id = _find_param(text, "ControlID")
    if not report_session or not control_id:
        return None
    params = urlencode({
        "ReportSession": report_session,
        "ControlID": control_id,
        "Culture": "1033", "CultureOverrides": "True",
        "UICulture": "1033", "UICultureOverrides": "True",
        "ReportStack": "1",
        "OpType": "Export", "FileName": "CauseList",
        "ContentDisposition": "OnlyHtmlInline", "Format": "MHTML",
    })
    return urljoin(BASE_URL, f"Reserved.ReportViewerWebControl.axd?{params}")


# ═══════════════════════════════════════════════════════════════════════════
# Phase 4 — MHT → HTML → table extraction
# ═══════════════════════════════════════════════════════════════════════════
# MHT (MIME HTML) is a multipart email-style container. We extract the
# text/html part and parse it for the SSRS data-grid table.
#
# SSRS renders data inside deeply-nested <table> elements. The real
# data-grid has a COLS attribute with N > 1. Layout tables have COLS="1"
# or no COLS attribute → we skip those.

def _extract_html_from_mht(mht_path: str) -> str:
    """Read an .mht file and return the decoded text/html parts."""
    with open(mht_path, "rb") as f:
        msg = BytesParser(policy=policy.default).parse(f)

    html_parts: List[str] = []

    def _walk(part):
        if part.is_multipart():
            for sub in part.get_payload():
                _walk(sub)
        elif part.get_content_type() == "text/html":
            payload = part.get_payload(decode=True)
            charset = part.get_content_charset() or "utf-8"
            try:
                html_parts.append(payload.decode(charset, errors="replace"))
            except Exception:
                html_parts.append(payload.decode("utf-8", errors="replace"))

    _walk(msg)
    if not html_parts:
        raise ValueError("No text/html part found in MHT file")
    return "\n".join(html_parts)


def _has_data_rows(html_text: str) -> bool:
    """Quick check: does the report HTML contain any data rows?

    Uses the same table-scanning heuristics as _extract_table_rows but
    returns bool instead of raising — call this BEFORE downloading MHT
    to avoid wasting bandwidth/disk on empty reports.
    """
    soup = BeautifulSoup(html_text, "html.parser")
    tables = soup.find_all("table")

    for table in tables:
        cols = table.get("cols")
        if cols is None or cols == "1":
            continue

        for tr in table.find_all("tr", recursive=False):
            cells = tr.find_all(["td", "th"], recursive=False)
            if not cells:
                cells = tr.find_all(["td", "th"])
            row = [_clean_text(cell.get_text(" ", strip=True)) for cell in cells]
            if not any(row):
                continue
            # Header row — skip
            if "S.No." in row and "Case ID" in row:
                continue
            # Found a real data row
            return True

    # Also check with recursive search (some SSRS layouts nest deeper)
    for table in tables:
        cols = table.get("cols")
        if cols is None or cols == "1":
            continue
        for tr in table.find_all("tr"):
            cells = tr.find_all(["td", "th"])
            row = [_clean_text(cell.get_text(" ", strip=True)) for cell in cells]
            if not any(row):
                continue
            if "S.No." in row and "Case ID" in row:
                continue
            return True

    return False


def _extract_table_rows(html_text: str) -> Tuple[List[str], List[List[str]]]:
    """Locate the SSRS data-grid table and return (header_rows, data_rows).

    Heuristics:
      - Skip tables with COLS=None or COLS="1" (layout tables)
      - Dedup by Case ID (column 1) — SSRS may split overflow pages
      - Dedup by full row text — catch any remaining duplicates
      - First row containing "S.No." AND "Case ID" is the header
    """
    soup = BeautifulSoup(html_text, "html.parser")
    tables = soup.find_all("table")

    seen_case_ids: set = set()
    seen_row_keys: set = set()
    header: List[str] = []
    data_rows: List[List[str]] = []

    for table in tables:
        cols = table.get("cols")
        if cols is None or cols == "1":
            continue

        for tr in table.find_all("tr", recursive=False):
            cells = tr.find_all(["td", "th"], recursive=False)
            if not cells:
                cells = tr.find_all(["td", "th"])
            row = [_clean_text(cell.get_text(" ", strip=True)) for cell in cells]
            if not any(row):
                continue

            # Dedup by Case ID (column index 1)
            case_id = row[1] if len(row) > 1 else ""
            if re.match(r"^\d{5}[A-Z]\d{9,10}$", case_id):
                if case_id in seen_case_ids:
                    continue
                seen_case_ids.add(case_id)

            # Dedup by full row text (backstop)
            row_key = "|".join(row)
            if row_key in seen_row_keys:
                continue
            seen_row_keys.add(row_key)

            # First row with "S.No." / "Case ID" = header
            if not header and "S.No." in row and "Case ID" in row:
                header = row
                continue

            data_rows.append(row)

    if not data_rows:
        raise ValueError("No data rows found in the report.")
    return header, data_rows


def _extract_metadata(html_text: str) -> Dict[str, str]:
    """Extract the hearing location (court name) from the report title.

    The report header reads:
      "In The Court of NAIB TEHSILDAR BHATTU KALAN"
    """
    soup = BeautifulSoup(html_text, "html.parser")
    text = soup.get_text(" ", strip=True)
    meta: Dict[str, str] = {}

    m = re.search(
        r"In\s+The\s+Court\s+of\s+(.+?)(?:\s+Revenue\s+Courts\s+Cases|\s{2,}|$)",
        text,
    )
    if m:
        meta["court_name"] = _clean_text(m.group(1))
    return meta


# ═══════════════════════════════════════════════════════════════════════════
# Load district-court mapping (shared across all calls)
# ═══════════════════════════════════════════════════════════════════════════

def _load_court_mapping() -> List[Dict]:
    """Load Rev_HR_Dist_Court_Mapping.json from the courts/ directory.

    Returns a list of objects, each with:
        vDistrict     → ASP.NET district dropdown value
        vCourtCode    → ASP.NET court dropdown value
        vDistrictName → human-readable district name
        vCourtName    → human-readable court name
    """
    mapping_path = os.path.join(
        os.path.dirname(__file__), "Rev_HR_Dist_Court_Mapping.json"
    )
    with open(mapping_path, "r", encoding="utf-8") as f:
        return json.load(f)


# ═══════════════════════════════════════════════════════════════════════════
# Haryana case number parser
# ═══════════════════════════════════════════════════════════════════════════

def _parse_hr_case_no(raw: str) -> dict:
    """Parse Haryana format: <type>/<no>/.../<year>. Year always last."""
    result = {"vCaseType": "", "vcaseno": "", "vCaseYear": 0}
    raw = re.sub(r"\s*/\s*", "/", raw)
    raw = re.sub(r"\s+", " ", raw).strip()
    parts = [p.strip() for p in raw.split("/") if p.strip()]
    if not parts:
        return result
    try:
        result["vCaseYear"] = int(parts[-1])
    except ValueError:
        pass
    if len(parts) >= 3:
        result["vCaseType"] = parts[0]
        result["vcaseno"] = "/".join(parts[1:-1])
    elif len(parts) == 2:
        result["vcaseno"] = parts[0]
    return result


# ═══════════════════════════════════════════════════════════════════════════
# PUBLIC API — Contract function
# ═══════════════════════════════════════════════════════════════════════════

def retrieve_district_court_data(
    date: str,
    date1: str,
    CAUSELIST_DATE_DIRECTORY_PATH: str,
) -> list:
    """
    Scrape Haryana Revenue Court cause list for a given date.

    Iterates over ALL district-court pairs from the mapping file.
    The user sends a date range; this function is called once per
    date by main.py, and internally loops over every court mapped
    to that district.

    Args:
        date:     "DD/MM/YYYY" — sent to the ASP.NET form date field
        date1:    "DD.MM.YYYY" — used for local folder / file naming
        CAUSELIST_DATE_DIRECTORY_PATH: absolute path to save/<date>/

    Yields:
        list[dict] — one batch per court-MHT, yielded immediately after parse.
        Main.py processes each batch before the next court is scraped.
    """
    court_mapping = _load_court_mapping()
    year = date1.split(".")[-1]
    total_yielded = 0
    total_batches = 0

    logger.info(
        f"Haryana: date={date}  courts to scrape: {len(court_mapping)}"
    )

    for entry in court_mapping:
        district_code = str(entry["vDistrict"])
        court_code    = str(entry["vCourtCode"])
        district_name = entry.get("vDistrictName", "")
        court_name_map = entry.get("vCourtName", "")

        logger.info(
            f"  ── district={district_code} ({district_name})  "
            f"court={court_code} ({court_name_map}) ──"
        )

        try:
            with _make_session() as session:

                # ── 1. Submit ASP.NET form ───────────────────────────
                submit_html = _submit_causelist_form(
                    session, district_code, court_code, date,
                )
                time.sleep(Config.REQUEST_SLEEP_TIME)

                # ── 2. ReportViewer async AJAX ──────────────────────
                report_text = _init_reportviewer(session)
                combined_text = submit_html + "\n" + report_text

                # ── 2.5. Check for data BEFORE downloading MHT ────────
                #     Many courts have no cases on a given date. The
                #     ReportViewer HTML shows page 1 — if there are zero
                #     rows on page 1, there are zero rows total.
                #     We probe the HTML (free) instead of downloading,
                #     saving, and parsing the MHT (I/O + disk + error).
                if not _has_data_rows(combined_text):
                    logger.info(
                        f"No cases for d={district_code} ({district_name}) "
                        f"c={court_code} ({court_name_map}) on {date}"
                    )
                    continue

                # ── 3. Resolve MHT export URL ───────────────────────
                axd_urls = _extract_axd_urls(combined_text)
                export_candidates = [
                    u for u in axd_urls
                    if "ReportSession=" in u and "ControlID=" in u
                ]
                export_url: Optional[str] = None
                if export_candidates:
                    export_url = _build_export_url_from_axd(
                        export_candidates[-1], fmt="MHTML",
                    )
                if not export_url:
                    export_url = _build_export_url_from_params(combined_text)
                if not export_url:
                    logger.error(
                        f"Could not build MHT URL for "
                        f"d={district_code} c={court_code}"
                    )
                    continue

                # ── 4. Download MHT ─────────────────────────────────
                dl_headers = HEADERS.copy()
                dl_headers.update({"Referer": REPORT_URL, "Accept": "*/*"})
                r = session.get(export_url, headers=dl_headers, timeout=180)
                r.raise_for_status()

                os.makedirs(CAUSELIST_DATE_DIRECTORY_PATH, exist_ok=True)

                # file_name is used as the "Filename" field in MongoDB
                # and as the sub-path for JSON/CSV/SMB copies.
                # Structure: REHR/2026/01.07.2026/Ambala_27/DC_Ambala_2/...
                safe_district = re.sub(r"[^\w\-_]", "_", district_name)
                safe_court    = re.sub(r"[^\w\-_]", "_", court_name_map)
                court_subdir  = f"{safe_court}_{court_code}"
                district_subdir = f"{safe_district}_{district_code}"
                mht_filename  = (
                    f"{date1}_{Config.COURT_CODE}"
                    f"_{district_code}_{court_code}.mht"
                )
                file_name = os.path.join(
                    Config.COURT_CODE, year, date1,
                    district_subdir, court_subdir, mht_filename,
                )
                mht_subdir = os.path.join(Config.DATA_DIR, os.path.dirname(file_name))
                os.makedirs(mht_subdir, exist_ok=True)
                mht_path = os.path.join(mht_subdir, os.path.basename(file_name))
                file_name = file_name.replace(os.sep, "/")  # normalize for MongoDB/JSON
                with open(mht_path, "wb") as f:
                    f.write(r.content)
                logger.info(
                    f"MHT saved: {mht_path} ({len(r.content):,} bytes)"
                )

            # ── 5. Parse MHT → extract rows ─────────────────────────
            html_text = _extract_html_from_mht(mht_path)
            meta = _extract_metadata(html_text)
            reported_court = meta.get("court_name", court_name_map)

            header, rows = _extract_table_rows(html_text)
            logger.info(
                f"  Rows: {len(rows)}  Court: {reported_court}"
            )

            # ── 6. Map columns → contract format ────────────────────
            col = {h: i for i, h in enumerate(header)}

            def _cell(key: str, row: list) -> str:
                idx = col.get(key, -1)
                return row[idx] if 0 <= idx < len(row) else ""

            def _clean_case_no(raw: str) -> str:
                raw = re.sub(r"\s*/\s*", "/", raw)
                raw = re.sub(r"\s+", " ", raw).strip()
                return raw

            court_rows = []
            for row in rows:
                raw_case_no = _cell("Case Number", row)
                parsed = _parse_hr_case_no(raw_case_no)
                ac = _cell("Advocate(P)", row) or _cell("Petitioner Advocate", row)
                rc = _cell("Advocate (R)", row) or _cell("Advocate(R)", row) or _cell("Respondent Advocate", row)
                advocate = f"{ac}, {rc}".strip(", ")
                court_rows.append({
                    "Item No":          _cell("S.No.", row),
                    "Case No":          _clean_case_no(raw_case_no),
                    "vCaseType":        parsed["vCaseType"],
                    "vcaseno":          parsed["vcaseno"],
                    "vCaseYear":        parsed["vCaseYear"],
                    "vCase_id":         _cell("Case ID", row),
                    "Applicant":        _cell("Petitioner", row),
                    "Respondent":       _cell("Respondent", row),
                    "Advocate":         advocate,
                    "AppCounsels":      ac,
                    "RespCounsels":     rc,
                    "Purpose":          _cell("Purpose", row),
                    "HearingDate":      date,
                    "Bench Type":       "",
                    "Bench":            "",
                    "HearingLocation":  reported_court,
                    "file_name":        file_name,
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
        f"Haryana: {total_yielded} records across {total_batches} courts for date {date}"
    )
