# Mp Revenue Causelist — Architecture

> **Timeline:** RERJ (Rajasthan) fork → MP Revenue → Multi-court platform  
> **Last updated:** 2026-07-01

---

## 1. Current Architecture

```
┌─────────────────────────────────────────────────────────────┐
│                         .env                                │
│   Infrastructure: MONGO_URI, SMB credentials, pool settings │
│   NEVER committed. .env.example is the template.            │
└──────────────────────┬──────────────────────────────────────┘
                       │ loaded once by python-dotenv
                  ┌────▼─────┐
                  │ courts/  │  ← one .env per court (overrides)
                  │ rev_mp   │     COURT_CODE, SCRAPER_MODULE,
                  │ rev_hryna│     DEDUP_FIELDS, dates
                  └────┬─────┘
                       │
┌──────────────────────▼──────────────────────────────────────┐
│                      config.py                              │
│   Config.COURT_CODE    Config.MONGO_URI                     │
│   Config.COLL_MAIN     Config.DEDUP_FIELDS                  │
│   Config.SMB_LOCAL_*   Config.SMB_LIVE_*                   │
│   Single import — every module reads from here.             │
└──────┬──────────┬──────────┬──────────┬─────────────────────┘
       │          │          │          │
  ┌────▼───┐ ┌───▼────┐ ┌───▼────┐ ┌───▼──────────┐
  │courts/ │ │ utils  │ │common  │ │ db_handlers   │
  │rev_mp  │ │  .py   │ │  .py   │ │    .py        │
  │rev_    │ │        │ │        │ │               │
  │hryna.py│ │data_   │ │parse_  │ │ get_courtid() │← JSON
  │        │ │prepara │ │case_   │ │ get_lookup_   │← JSON
  │        │ │tion()  │ │number()│ │ mappings()    │← JSON
  │        │ │save_   │ │SMB I/O │ │               │
  │        │ │file()  │ │        │ │ db_insertion_ │
  │        │ │        │ │        │ │ updation()    │← MongoDB
  └────────┘ └────────┘ └────────┘ └──────┬────────┘
                                          │
                                   ┌──────▼──────────┐
                                   │ db_operations   │
                                   │ MongoClient(    │
                                   │   uri,          │
                                   │   maxPoolSize=  │
                                   │   10,           │
                                   │   minPoolSize=  │
                                   │   2,            │
                                   │   timeoutMS=    │
                                   │   5000)         │
                                   └─────────────────┘

Fixed from original:
  ✓ .env for secrets — never committed
  ✓ config.py — single source of truth
  ✓ Config.COURT_CODE replaces all "REMP" hardcodes
  ✓ Connection pool capped (max 10) with 5s timeout
  ✓ New court = courts/<name>.env + courts/<name>.py (2 files)
  ✓ Reference lookups loaded from JSON files (0 MongoDB connections)
  ✓ Dynamic attributes[] per court — no schema migration ever
```

---

## 2. MongoDB — Connection Architecture

### 2.1 Connection lifecycle

```
MongoDBConnector.__init__(uri, db, collection)
  ┌────────────────────────────────────────────────────┐
  │  MongoClient(                                       │
  │      uri,                                           │
  │      maxPoolSize=10,        ← cap at 10 concurrent  │
  │      minPoolSize=2,         ← keep 2 sockets warm   │
  │      serverSelectionTimeoutMS=5000  ← fail in 5s    │
  │  )                                                  │
  │  TCP sockets are LAZY — opened on first operation   │
  └────────────────────────────────────────────────────┘

  with connector as conn:   ← __enter__
    conn.bulk_check()        ← pool borrows 1 socket
    conn.bulk_inserts()      ← same or new socket
    conn.bulk_deletes()      ← same or new socket
  ← __exit__ → client.close()  ← ALL sockets closed
```

### 2.2 Connections per scraper run

```
Run start
  │
  ├─ get_courtid()          → JSON file → 0 connections
  ├─ get_lookup_mappings()  → JSON file → 0 connections
  │
  └─ for each date:
       └─ db_insertion_updation()  → MongoDBConnector → with
            ├─ bulk_check()       (read existing, <1s)
            ├─ save_file()        (disk, inside with, <100ms)
            ├─ bulk_inserts()     (write new, <1s)
            ├─ bulk_deletes()     (remove dupes, <1s)
            └─ __exit__ → close   (pool released)
```

**1 MongoDB connection per scraper run.** All reference data (court ID, case types, districts, appeal types) loads from static JSON files in `courts/`.

### 2.3 Pool configuration

| Parameter | Value | Rationale |
|-----------|-------|-----------|
| `maxPoolSize` | 10 | More than enough for 1 scraper instance |
| `minPoolSize` | 2 | Avoid cold-start TCP handshake |
| `serverSelectionTimeoutMS` | 5000 | Don't hang if MongoDB is unreachable |

---

## 3. Configuration — Layered `.env`

### 3.1 Loading order

```
1. Root .env           → MONGO_URI, SMB creds (shared infra)
2. courts/<COURT>.env  → COURT_CODE, SCRAPER_MODULE, DEDUP_FIELDS, dates
3. OS environment      → highest priority (cron / systemd injection)
```

`load_dotenv(override=False)` for root, then `load_dotenv(override=True)` for court-specific.

### 3.2 `config.py` values

```python
from config import Config

# ── Court identity ──
Config.COURT_CODE         # "REMP" | "REHR" | ...

# ── MongoDB ──
Config.MONGO_URI          # "mongodb://host:port/"
Config.MONGO_DB           # "casewatch"
Config.COLL_MAIN          # "revenue" (only collection used at runtime)
Config.MONGO_POOL_MAX     # 10
Config.MONGO_TIMEOUT_MS   # 5000

# ── Dedup ──
Config.DEDUP_FIELDS       # ["vcourt","vCaseType","vcaseno","vCaseYear","vDistrict"]

# ── SMB (composed helpers) ──
Config.smb_local_conn()   # (user, pass, domain, machine)
Config.smb_local_addr()   # (host, port)
Config.smb_live_conn()    # (user, pass, domain, machine)
Config.smb_live_addr()    # (host, port)

# ── Scraper ──
Config.SCRAPER_MODULE     # "courts.rev_mp" | "courts.rev_hryna"
Config.DATA_DIR           # "save"
Config.CAUSELIST_DATE_RANGE  # 10
Config.SCRIPT_WAIT_TIME   # 7200
```

---

## 4. Code Base — File Map

```
revenue-causelist/
│
├── main.py                    ← orchestrator, never changes per court
├── config.py                  ← single source of truth
│
├── .env                       ← infrastructure (Mongo URI, SMB creds)
├── .env.example               ← template (safe to commit)
├── .gitignore
│
├── courts/
│   ├── __init__.py            ← package + crawler contract docs
│   ├── rev_mp.env             ← MP Revenue config
│   ├── rev_mp.py              ← MP Revenue crawler
│   ├── rev_hryna.env          ← Haryana Revenue config
│   ├── rev_hryna.py           ← Haryana Revenue crawler
│   │
│   ├── Rev_HR_Dist_Court_Mapping.json  ← Haryana district↔court routes
│   │
│   ├── tblRevenueVCourt.json   ← Court ID lookup (static reference)
│   ├── tblrevCaseWiseType.json ← Case-type lookup (static reference)
│   ├── tblrevdistricts.json    ← District lookup (static reference)
│   └── tblrevAppealType.json   ← Appeal-type lookup (static reference)
│
├── run.sh                      ← Linux multi-court launcher
├── RUNBOOK.md                  ← How to run, schedule, add courts
├── ARCHITECTURE.md             ← This file
│
└── components/
    ├── database/
    │   ├── db_handlers.py      ← get_courtid(), get_lookup_mappings(),
    │   │                         db_insertion_updation()
    │   ├── db_operations.py    ← MongoDBConnector (PyMongo wrapper)
    │   └── log_decorator/      ← @log_function_call
    ├── utils/
    │   ├── utils.py            ← data_preparation(), save_file()
    │   └── common.py           ← parse_case_number(), SMB I/O, helpers
    └── logger/
        └── logger.py           ← RotatingFileHandler
```

### 4.1 Layer responsibilities

| Layer | File | Domain-aware? |
|-------|------|---------------|
| **Orchestration** | `main.py` | No |
| **Configuration** | `config.py` | No |
| **Crawler** | `courts/*.py` | **Yes — per court** |
| **Data preparation** | `utils/utils.py` | Schema (fixed fields + dynamic attributes) |
| **Case parsing** | `utils/common.py` | **Yes — format-specific** |
| **I/O** | `utils/common.py` | No (uses `Config.COURT_CODE`) |
| **DB handlers** | `database/db_handlers.py` | No (uses `Config.*`) |
| **DB connector** | `database/db_operations.py` | **No** |
| **Reference data** | `courts/*.json` | **Yes — per court** |

---

## 5. Adding a New Court

### Step 1 — Copy a `.env` from an existing court

```bash
cp courts/rev_mp.env courts/rev_rajasthan.env
```

Edit:
```env
COURT_CODE=RERH
COLL_MAIN=revenue
SCRAPER_MODULE=courts.rev_rajasthan
DEDUP_FIELDS=vcourt,vCaseType,vcaseno,vCaseYear,vDistrict
RUN_SPECIFIC_DATES=true
CAUSELIST_START_DATE=01/07/2026
CAUSELIST_END_DATE=10/07/2026
```

### Step 2 — Export lookup tables as JSON

```bash
mongoexport --db casewatch --collection tblRevenueVCourt --out courts/tblRevenueVCourt.json
mongoexport --db casewatch --collection tblrevCaseWiseType --out courts/tblrevCaseWiseType.json
mongoexport --db casewatch --collection tblrevdistricts --out courts/tblrevdistricts.json
mongoexport --db casewatch --collection tblrevAppealType --out courts/tblrevAppealType.json
```

Add `vCourt: "RERH"` entries to the applicable JSON files if Rajasthan has its own case types, districts, or appeal types.

### Step 3 — Create the crawler

```python
# courts/rev_rajasthan.py

def retrieve_district_court_data(date, date1, directory_path):
    """
    date:     DD/MM/YYYY
    date1:    DD.MM.YYYY
    directory_path: absolute path to save/<date>/
    
    Returns: list[dict] with 9 standard keys + any extra keys
             (extra keys auto-flow into attributes[] in MongoDB)
    """
    ...
```

### Step 4 — Dropdown route mapping (if applicable)

Create `courts/Rev_RJ_Dist_Court_Mapping.json` with district↔court mappings (Haryana pattern).

### Step 5 — Run

```powershell
$env:COURT = "rev_rajasthan"
python main.py
```

### That's it. 2-3 files. Zero shared-code changes.

---

## 6. Data Flow — End to End

```
.env + courts/<court>.env ──→ config.py ──→ all modules

main.py
  │
  ├─ get_courtid() ──→ courts/tblRevenueVCourt.json ──→ courtid: int
  │
  ├─ get_lookup_mappings() ──→ courts/*.json (3 files) ──→ {text: iid} × 3
  │
  └─ for each date:
      │
      ├─ retrieve_district_court_data(date, date1, dir)
      │   ├─ Crawl government website (ASP.NET / SSRS / ...)
      │   ├─ Parse table → extract rows
      │   ├─ Save HTML/MHT → save/<COURT_CODE>/<year>/<date>/...
      │   └─ Return list[dict] (9 standard keys + optional extras)
      │
      ├─ data_preparation(all_data, courtid, ...)
      │   ├─ Standard fields: vItemNo, AppealNo, vCaseType, vcaseno, ...
      │   ├─ Lookup IDs: CaseTypeId, DistrictId, AppealTypeId (from JSON)
      │   ├─ Crawler extras → attributes[] array (auto, no schema change)
      │   ├─ Identity UIDs → court_instance_uid, case_uid, cause_listing_uid,
      │   │   list_context_uid, latest_row_hash, run_id
      │   └─ Return 44-field MongoDB-ready documents
      │
      ├─ move_file_live() ──→ SMB live share (os.walk preserves tree)
      │
      ├─ db_insertion_updation()
      │   ├─ save_file() → JSON + CSV alongside HTML/MHT
      │   ├─ bulk_check({"case_uid": {"$in": [...]}}) → fetch by case_uid
      │   ├─ merge arrCauselistDate across all dates for same case_uid
      │   ├─ bulk_upsert() → UpdateOne(upsert=True) per record
      │   └─ bulk_update_many() → mark records not in scrape as inactive
      │
      └─ move_file_local() ──→ SMB backup share
```

---

## 7. Key Decisions Log

| Decision | Why |
|----------|-----|
| `.env` over `config.yaml` | Secrets isolation, 12-factor, AI safety |
| `config.py` as single source | One import, typed, no dict threading |
| `Config.COURT_CODE` over `"REMP"` | Multi-court without touching logic |
| `MongoDBConnector` context manager | Guaranteed `close()` on exit — zero leaks |
| Connection pool limits | Protect MongoDB from exhaustion |
| JSON for lookup tables | 0 DB connections for static reference data |
| `attributes[]` for dynamic fields | New court = new crawler, zero shared-code changes |
| `DEDUP_FIELDS` in config | Business rules without code changes |
| `save_file()` before DB writes | File exists even if network dies mid-insert |
| `os.walk` SMB copy | Handles nested court directory trees |
| Per-date SMB replace (not wipe) | Overlapping runs don't destroy unrelated data |
| `case_uid` = SHA256(raw) | Deterministic case identity, same input = same UID |
| `cause_listing_uid` per (case + date) | Uniquely identifies one listing on one date |
| `is_active_in_latest_scrape` flag | Marks records dropped from today's list (no delete) |
| Upsert over delete+insert | Avoids index thrashing when website updates serials |
| `$setOnInsert` for createdon | Preserves original creation timestamp across updates |
| Fetch by `case_uid` instead of `vcourt` | Targeted query — avoids loading entire court |
| Dropdown codes NOT in permanent identity | Website values change (Bombay HC: "nagpur" → "04") |
| `last_seen_run_id` tracking | Traces which scrape run last confirmed this record |
| 4 indexes only (not 8) | Every index has write overhead. Only keep what queries actually hit. |
| Partial unique on `cause_listing_uid` | Legacy docs lack the field; `$type: "string", $gt: ""` excludes them |
| `vItemNoNum` over `vItemNo` for sort | String sort = 1,10,2,3… Integer = 1,2,3,10… |
| No `idx_mark_missing` | Prefix already covered by `idx_daily_display`; $nin queries aren't selective |

---

## 8. Document Schema — Fixed Fields + `attributes[]`

### 8.1 Design

Every court has the same 24 top-level fields. State-specific fields (dropdown values, case IDs, categories) go into a single `attributes` array. One schema, 30 states, zero migration.

```json
{
  "vItemNo": "1",
  "AppealNo": "tsm/63-P/2019",
  "vcourt": "REHR",
  "vCauselistDate": "2026-06-03T00:00:00.000Z",
  "Applicant": "BHAJAN LAL",
  "...": "...",

  "attributes": [
    {"k": "CaseID",       "v": "52708Y2790069119"},
    {"k": "DistrictCode", "v": "28"},
    {"k": "Category",     "v": "Taksim"}
  ]
}
```

| Field | Purpose |
|-------|---------|
| `k` | Key name |
| `v` | Value (always string) |

**MP:** `attributes: []` (empty — no state-specific fields)  
**Haryana:** `attributes: [{CaseID, DistrictCode, CourtCode}]`  
**Rajasthan:** `attributes: [{District, CourtType, CourtName}]`  

### 8.2 MongoDB Indexes

**4 required + 1 optional.** The `_id` default index is NOT counted — MongoDB creates it automatically.

#### Required (4)

```javascript
use casewatch

// 1. Cause listing unique constraint — the upsert filter key.
//    PARTIAL: only enforces docs with a real cause_listing_uid string.
//    Legacy docs without this field are silently excluded.
db.revenue.createIndex(
  { cause_listing_uid: 1 },
  {
    unique: true,
    name: "uq_cause_listing_uid",
    partialFilterExpression: {
      cause_listing_uid: { $type: "string", $gt: "" }
    }
  }
);

// 2. Case timeline — "ye case kab-kab listed hua?"
//    Also services the upsert pre-fetch: { case_uid: { $in: [...] } }
db.revenue.createIndex(
  { case_uid: 1, vCauselistDate: -1 },
  { name: "idx_case_timeline" }
);

// 3. Daily display — "court X ki date Y ki list serial order me"
//    Uses vItemNoNum (int) — not vItemNo (string) — for correct sort:
//    1, 2, 3, 10, 20 instead of 1, 10, 11, 2, 3
db.revenue.createIndex(
  { court_instance_uid: 1, vCauselistDate: 1, vItemNoNum: 1 },
  { name: "idx_daily_display" }
);

// 4. Dynamic attribute search — {k, v} only, v always string
db.revenue.createIndex(
  { vcourt: 1, "attributes.k": 1, "attributes.v": 1 },
  { name: "idx_dynamic_attributes" }
);
```

#### Optional (1)

```javascript
// 5. Appeal lookup — "AppealNo X kab-kab listed hua?"
//    Skip if all search goes through case_uid or source_case_identity.
db.revenue.createIndex(
  { vcourt: 1, AppealNo: 1, vCauselistDate: -1 },
  { name: "idx_appeal_lookup" }
);
```

#### NOT created

| Index | Why skipped |
|-------|-------------|
| `idx_mark_missing_after_run` | Redundant — `idx_daily_display` already covers the `{court_instance_uid, vCauselistDate}` prefix. $nin queries are not selective anyway. |
| `idx_court_source` | Not queried yet. Add later only if code does `{court_instance_uid, source_case_identity}` lookups. |
| `idx_daily_court` (legacy) | Uses `vItemNo` string → wrong sort order. Deprecate; drop once frontend switches to `vItemNoNum`. |
| `idx_dedup_key` (legacy) | Was used by old delete+insert pattern. New upsert fetches by `case_uid`. Keep for now, audit with `$indexStats`, drop if unused. |

> **On legacy indexes:** They add write overhead on every insert/update. After a few production runs, run `db.revenue.aggregate([{ $indexStats: {} }])` and drop any index with zero `accesses.ops`.

### 8.3 Query rules

```javascript
// ✅ CORRECT — $elemMatch ensures same array element
db.revenue.find({
  vcourt: "REHR",
  attributes: {
    $elemMatch: { k: "vCase_id", v: "03807L2010432126" }
  }
});

// ❌ WRONG — k and v could match different array elements
db.revenue.find({
  "attributes.k": "vCase_id",
  "attributes.v": "03807L2010432126"
});
```
