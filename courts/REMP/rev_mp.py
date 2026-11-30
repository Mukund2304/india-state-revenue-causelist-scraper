"""
MP Revenue (REMP) Court crawler — https://bor.mp.gov.in/CauseList

This module implements the `retrieve_district_court_data` contract required
by the base crawler specification (see courts/__init__.py).

To replace with a different court:
    1. Create  courts/<state>.py  with the same function signature
    2. Create  courts/<state>.env  with the court's config
    3. Run    COURT=<state> python main.py
"""

import os
import time
from bs4 import BeautifulSoup
import requests

from components.logger.logger import CustomLogger
from config import Config

logger = CustomLogger()

# ── MP-specific constants ────────────────────────────────────────────────
BASE_URL = "https://bor.mp.gov.in"
URL = "https://bor.mp.gov.in/CauseList"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/125.0.0.0 Safari/537.36"
    ),
    "Accept": (
        "text/html,application/xhtml+xml,application/xml;"
        "q=0.9,image/avif,image/webp,*/*;q=0.8"
    ),
    "Accept-Language": "en-US,en;q=0.9,hi;q=0.8",
    "Referer": "https://bor.mp.gov.in/CauseList",
    "Origin": "https://bor.mp.gov.in",
    "Connection": "keep-alive",
}


# ── Session helpers ─────────────────────────────────────────────────────

def _make_session():
    s = requests.Session()
    s.headers.update(HEADERS)
    s.trust_env = True
    return s


def _safe_get(session, url):
    """GET with manual HTTPS redirect and retries."""
    retries = Config.REQUEST_RETRY_COUNT
    for attempt in range(retries):
        try:
            r = session.get(url, timeout=(30, 180), allow_redirects=False, verify=True)

            if r.status_code in (301, 302, 303, 307, 308):
                location = r.headers.get("Location", "")
                if location.startswith("http://bor.mp.gov.in"):
                    location = location.replace("http://bor.mp.gov.in", "https://bor.mp.gov.in", 1)
                elif location.startswith("/"):
                    from urllib.parse import urljoin
                    location = urljoin(BASE_URL, location)
                r = session.get(location, timeout=(30, 180), allow_redirects=False, verify=True)

            r.raise_for_status()
            return r
        except requests.RequestException as e:
            logger.warning(f"GET attempt {attempt+1} failed: {e}")
            if attempt < retries - 1:
                time.sleep(2 ** attempt)
    raise RuntimeError(f"GET failed after {retries} attempts")


def _safe_post(session, url, payload):
    """POST with manual HTTPS redirect and retries."""
    retries = Config.REQUEST_RETRY_COUNT
    for attempt in range(retries):
        try:
            r = session.post(url, data=payload, timeout=(30, 180), allow_redirects=False, verify=True)

            if r.status_code in (301, 302, 303, 307, 308):
                location = r.headers.get("Location", "")
                if location.startswith("http://bor.mp.gov.in"):
                    location = location.replace("http://bor.mp.gov.in", "https://bor.mp.gov.in", 1)
                elif location.startswith("/"):
                    from urllib.parse import urljoin
                    location = urljoin(BASE_URL, location)
                r = session.post(location, data=payload, timeout=(30, 180), allow_redirects=False, verify=True)

            r.raise_for_status()
            return r
        except requests.RequestException as e:
            logger.warning(f"POST attempt {attempt+1} failed: {e}")
            if attempt < retries - 1:
                time.sleep(2 ** attempt)
    raise RuntimeError(f"POST failed after {retries} attempts")


def _get_hidden_fields(soup):
    """Extract ASP.NET hidden input fields."""
    payload = {}
    for inp in soup.select("input[type=hidden][name]"):
        payload[inp["name"]] = inp.get("value", "")
    return payload


def _clean_cell(cell):
    """Extract clean text from a table cell."""
    if cell is None:
        return ""
    text = cell.get_text(" ", strip=True)
    return " ".join(text.split())


# ── MP case number parser ──────────────────────────────────────────────

def _parse_mp_case_no(case_str: str) -> dict:
    """Parse MP format: <type>-<no>/<year>/<district>/<appeal>"""
    result = {"vCaseType": "", "vcaseno": "", "vCaseYear": 0,
              "vDistrict": "", "vappealType": ""}
    if not case_str:
        return result
    parts = case_str.strip().split("/")
    first = parts[0].strip() if parts else ""
    if "-" not in first or len(parts) < 4:
        return result
    idx = first.rfind("-")
    result["vCaseType"] = first[:idx + 1].rstrip('-').strip()
    result["vcaseno"] = first[idx + 1:].strip()
    try:
        result["vCaseYear"] = int(parts[1].strip())
    except ValueError:
        pass
    result["vDistrict"] = parts[2].strip()
    result["vappealType"] = "/".join(parts[3:]).strip()
    return result


# ── Public API — the required contract ──────────────────────────────────

def retrieve_district_court_data(date, date1, CAUSELIST_DATE_DIRECTORY_PATH):
    """
    Scrape cause list data from MP Revenue website for a given date.

    Contract (see courts/__init__.py):
        date:     DD/MM/YYYY (for ASP.NET form POST)
        date1:    DD.MM.YYYY (for directory / file naming)
        directory_path: Absolute path to save/<date>/

        Returns: list[list[dict]] — list of batches (one inner list per file).
            Each inner dict has keys: Item No, Case No, Applicant,
            Respondent, HearingDate, Bench Type, Bench, HearingLocation, file_name
    """
    date_parts = date.split("/")
    date_ymd = f"{date_parts[2]}-{date_parts[1]}-{date_parts[0]}"

    all_data = []

    try:
        with _make_session() as session:
            # Step 1: GET the page to capture hidden ASP.NET fields
            logger.info(f"Fetching initial page for date: {date}")
            r = _safe_get(session, URL)
            soup = BeautifulSoup(r.text, "html.parser")

            # Step 2: Build POST payload
            payload = _get_hidden_fields(soup)
            payload["__EVENTTARGET"] = ""
            payload["__EVENTARGUMENT"] = ""
            payload["ctl00$ContentPlaceHolder1$txtSearch"] = ""
            payload["ctl00$ContentPlaceHolder1$txtFromDate"] = date_ymd
            payload["ctl00$ContentPlaceHolder1$Btnstatus"] = "Search"

            logger.info(f"Hidden fields found: {list(payload.keys())}")

            # Step 3: POST search
            logger.info(f"Searching cause list for date: {date}")
            time.sleep(Config.REQUEST_SLEEP_TIME)

            post_res = _safe_post(session, URL, payload)

            # Step 4: Save ONLY the causelist table as HTML
            soup2 = BeautifulSoup(post_res.text, "html.parser")
            table = soup2.find("table", id="ContentPlaceHolder1_grdCaseList")

            if table is None:
                logger.warning(
                    f"No causelist table found for date {date}. "
                    f"No HTML file saved."
                )
                return all_data

            # ── Build clean HTML with just the table ─────────────────────
            table_html = f"""<!DOCTYPE html>
<html lang="hi">
<head>
<meta charset="utf-8">
<title>Revenue Causelist {date}</title>
<style>
    table {{ border-collapse: collapse; width: 100%; font-family: Arial, sans-serif; }}
    th, td {{ border: 1px solid #333; padding: 6px 10px; text-align: left; }}
    th {{ background-color: #f2f2f2; font-weight: bold; }}
    tr:nth-child(even) {{ background-color: #fafafa; }}
</style>
</head>
<body>
{str(table)}
</body>
</html>"""

            file_name = os.path.join(
                Config.COURT_CODE,
                date1.split(".")[-1],
                date1,
                f"{date1}_{Config.COURT_CODE}.html",
            )
            html_subdir = os.path.join(Config.DATA_DIR, os.path.dirname(file_name))
            os.makedirs(html_subdir, exist_ok=True)
            full_path = os.path.join(html_subdir, os.path.basename(file_name))
            file_name = file_name.replace(os.sep, "/")  # normalize for MongoDB/JSON

            with open(full_path, "w", encoding="utf-8") as f:
                f.write(table_html)

            logger.info(f"HTML table saved: {full_path}")
            # Step 5: Extract data rows — header-based (dict, not positional index)
            rows = table.find_all("tr")
            if not rows:
                return [all_data] if all_data else []

            # Build header → index mapping from first row
            header_cells = rows[0].find_all(["th", "td"])
            header_map = {}
            for i, cell in enumerate(header_cells):
                key = _clean_cell(cell).strip()
                if key:
                    header_map[key] = i
            logger.info(f"MP table headers: {list(header_map.keys())}")

            # Dict-based lookup — exact match first, then substring fallback
            def _col(names, cells):
                keys = names if isinstance(names, list) else [names]
                # Try exact match
                for key in keys:
                    idx = header_map.get(key, -1)
                    if 0 <= idx < len(cells):
                        val = _clean_cell(cells[idx])
                        if val:
                            return val
                # Substring fallback (handles bilingual headers)
                for key in keys:
                    kl = key.lower()
                    for hdr, idx in header_map.items():
                        if kl in hdr.lower():
                            if 0 <= idx < len(cells):
                                val = _clean_cell(cells[idx])
                                if val:
                                    return val
                return ""

            # Positional fallback (old behavior — survives header changes)
            def _pos(idx, cells):
                return _clean_cell(cells[idx]) if idx < len(cells) else ""

            dup_check = []

            for row in rows[1:]:
                cells = row.find_all("td")
                if len(cells) < 8:
                    continue

                case_no = _col(["Case No", "प्रकरण क्रमांक"], cells)
                if not case_no:
                    # Fallback: positional index (old code)
                    case_no = _pos(1, cells)

                if not case_no or case_no in dup_check:
                    continue
                dup_check.append(case_no)

                parsed = _parse_mp_case_no(case_no)

                all_data.append({
                    "Item No":          _col(["Item No", "क्रमांक"], cells) or _pos(0, cells),
                    "Case No":          case_no,
                    "vCaseType":        parsed["vCaseType"],
                    "vcaseno":          parsed["vcaseno"],
                    "vCaseYear":        parsed["vCaseYear"],
                    "vDistrict":        parsed["vDistrict"],
                    "vappealType":      parsed["vappealType"],
                    "Applicant":        _col(["Applicant", "आवेदक"], cells) or _pos(2, cells),
                    "Respondent":       _col(["Respondent", "प्रत्यर्थी", "अनावेदक"], cells) or _pos(3, cells),
                    "Advocate":         _col(["Advocate", "Advocates", "अधिवक्ता"], cells),
                    "AppCounsels":      _col(["AppCounsels", "आवेदक अधिवक्ता"], cells) or _pos(8, cells),
                    "RespCounsels":     _col(["RespCounsels", "प्रत्यर्थी अधिवक्ता"], cells) or _pos(9, cells),
                    "HearingDate":      _col(["Hearing Date", "सुनवाई दिनांक"], cells) or _pos(4, cells),
                    "Bench Type":       _col(["Bench Type", "पीठ प्रकार"], cells) or _pos(5, cells),
                    "Bench":            _col(["Bench", "पीठ"], cells) or _pos(6, cells),
                    "HearingLocation":  _col(["Hearing Location", "सुनवाई स्थान"], cells) or _pos(7, cells),
                    "file_name":        file_name,
                })

            logger.info(
                f"Data Found for Date: {date}, Records: {len(all_data)}"
            )

    except Exception as e:
        logger.error(f"Error scraping date {date}: {e}")

    return [all_data] if all_data else []