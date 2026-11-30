# New Crawler Quickstart — Himachal Pradesh Revenue

> Copy-paste into new session as context. Never modify files outside `courts/REHP/`.

---

## Contract

Every crawler must implement ONE function that yields lists of dicts:

```python
def retrieve_district_court_data(date, date1, CAUSELIST_DATE_DIRECTORY_PATH):
    """
    date:     "DD/MM/YYYY"
    date1:    "DD.MM.YYYY"
    path:     save/<COURT_CODE>/<year>/<date>/

    Yields:   list[dict] — one batch per page/bench/court
    """
    court_rows = []
    # ... download, parse, build rows ...
    yield court_rows
```

## Required keys in each row dict

```python
{
    "Item No":          str,    # Serial number from table
    "Case No":          str,    # Raw case/appeal number (clean format)
    "vCaseType":        str,    # Parsed from Case No (or "" if not applicable)
    "vcaseno":          str,    # Parsed case number
    "vCaseYear":        int,    # Parsed year
    "Applicant":        str,    # Petitioner name
    "Respondent":       str,    # Respondent name
    "HearingDate":      str,    # "DD/MM/YYYY" (pass through the `date` param)
    "Bench Type":       str,    # "Single" / "Division" / "" if unknown
    "Bench":            str,    # Judge name(s) — goes to arrJudgeDetails
    "HearingLocation":  str,    # Court/bench location name
    "file_name":        str,    # Relative path to saved source file
}
```

## Optional keys (auto-flow to `attributes[]`)

Any key NOT in the required list automatically goes to the `attributes` array in MongoDB/CSV/JSON. Examples:
```python
{
    "vDistrict":    str,    # District name
    "DistrictCode": str,    # Dropdown code
    "CourtCode":    str,    # Dropdown code
    "Purpose":      str,    # Hearing purpose
    "Advocate":     str,    # Combined advocate names → arrAdvocateDetails
    "AppCounsels":  str,    # Petitioner advocate
    "RespCounsels": str,    # Respondent advocate
    "vCase_id":     str,    # Portal-specific Case ID (Haryana pattern)
    # ... any court-specific field
}
```

## Files to create

```
courts/REHP/
├── .env                       # Copy from REHR, edit COURT_CODE=REHP, SCRAPER_MODULE
├── __init__.py                # Empty file
└── rev_himachal.py            # Your crawler with retrieve_district_court_data()
```

Also add entry to `courts/shared/tblRevenueVCourt.json`:
```json
{"iid": 5, "vCourtVal": "REHP", "vCourtName": "HimachalPradesh", "Active": 1}
```

## Files NEVER to touch

```
main.py, config.py
components/utils/utils.py, common.py, uid_helpers.py
components/database/db_handlers.py, db_operations.py
components/logger/logger.py
courts/REMP/*, courts/REHR/*
```

## Key design rules

1. **Dict lookup, never positional index** for table columns
2. **Parser lives in crawler** — not in shared code
3. **Extra keys → attributes[]** automatically
4. **Case No format**: clean whitespace around `/`, collapse spaces
5. **File naming**: `COURT_CODE/year/date/subfolder/filename.ext`
6. **Yield batches** — one batch per page/court, not accumulate all

## Example: Minimal crawler for table-based website

```python
def retrieve_district_court_data(date, date1, path):
    # Download
    html = session.post(url, data=payload).text
    soup = BeautifulSoup(html, "html.parser")

    # Build header→index map from <th> cells
    header_map = {}
    for i, th in enumerate(table.find_all("th")):
        header_map[th.get_text(strip=True)] = i

    def col(name, cells):
        idx = header_map.get(name, -1)
        return cells[idx].get_text(strip=True) if 0 <= idx < len(cells) else ""

    # Parse case number (write your own parser)
    def parse_case(raw):
        parts = raw.strip().split("/")
        return {"vCaseType": parts[0] if len(parts)>2 else "",
                "vcaseno": parts[1] if len(parts)>1 else parts[0],
                "vCaseYear": int(parts[-1]) if parts[-1].isdigit() else 0}

    # Extract rows
    rows = []
    for tr in table.find_all("tr")[1:]:
        cells = tr.find_all("td")
        parsed = parse_case(col("Case No", cells))

        rows.append({
            "Item No":          col("S.No.", cells),
            "Case No":          col("Case No", cells),
            "vCaseType":        parsed["vCaseType"],
            "vcaseno":          parsed["vcaseno"],
            "vCaseYear":        parsed["vCaseYear"],
            "Applicant":        col("Applicant", cells),
            "Respondent":       col("Respondent", cells),
            "HearingDate":      date,
            "Bench Type":       col("Bench Type", cells) or "",
            "Bench":            col("Bench", cells) or "",
            "HearingLocation":  col("Court Name", cells) or "",
            "file_name":        f"REHP/{date1.split('.')[-1]}/{date1}/{date1}_REHP.html",
            # Court-specific extras → attributes[]
            "District":         col("District", cells),
        })

    # Save source file
    os.makedirs(os.path.join("save", os.path.dirname(rows[0]["file_name"])), exist_ok=True)
    with open(os.path.join("save", rows[0]["file_name"]), "w", encoding="utf-8") as f:
        f.write(str(table))

    yield rows
```

## Run

```powershell
$env:COURT = "REHP"
python main.py
```