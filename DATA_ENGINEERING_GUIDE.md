# Data Engineering Guide — Revenue CauseList

> **Audience:** .NET Team, QA, Backend, DBAs  
> **Purpose:** Why these columns exist, how to query them, and what you get.

---

## 1. UID Columns — What & Why

| Column | Example | Purpose | .NET Use? |
|--------|---------|---------|-----------|
| `court_instance_uid` | `REMP_UJJAIN` | Which bench? — stable, no numeric IDs | ✅ Filter by bench |
| `case_uid` | `<sha256>` | **Primary key.** One case = one record | ✅ Case lookup |
| `case_uid_raw` | `REVENUE\|REMP\|...` | Debug: why different UIDs? | ❌ Debug only |
| `cause_listing_uid` | Same as `case_uid` | Reserved for future per-date splitting | ❌ Ignore |
| `cause_listing_uid_raw` | Same as `case_uid_raw` | Debug companion | ❌ Debug only |
| `source_case_identity` | `SOURCE_CASE_ID\|03807L2010432126` | External identifier | ❌ Debug only |
| `list_context_uid` | `<sha256>` | Which list type? (daily/supplemental) | ❌ Internal |
| `list_context_uid_raw` | `REMP_UJJAIN\|DAILY_CAUSE_LIST` | Debug companion | ❌ Debug only |
| `latest_row_hash` | `<sha256>` | **Change detection** (2PM vs 5PM) | ❌ Internal |
| `latest_row_hash_raw` | `1\|निगरानी-2588/...\|राम लाल\|...` | Debug: what 7 fields were hashed? | ❌ Debug only |
| `last_seen_run_id` | `REMP_REMP_UJJAIN_20260715_1430` | **Audit trail** — last scrape confirming this case | ⚠️ "Last Updated" |
| `run_id` | Same (on first insert) | First scrape discovering this case | ⚠️ "First Seen" |
| `is_active_in_latest_scrape` | `true` / `false` | On today's list? | ✅ Today's listing filter |
| `vItemNoNum` | `2` (int) | Correct sort: 1,2,3,10,20 | ✅ Sort by this, NOT vItemNo |

### .NET Team: 5 columns you need

```javascript
court_instance_uid          // Filter: which bench
case_uid                    // Lookup: specific case (O(1))
vCauselistDate              // Filter: which date
is_active_in_latest_scrape  // Filter: today's cases
vItemNoNum                  // Sort: correct numeric order
```

---

## 2. Arrays

| Column | Source | Example |
|--------|--------|---------|
| `arrAdvocateDetails` | Crawler "Advocate" key | `["ABC, XYZ"]` |
| `arrJudgeDetails` | Crawler "Bench" key | `["SH. SANJEEV JHA"]` |
| `arrCauselistDate` | DB merge logic | `["2026-06-03", "2026-07-15"]` |
| `attributes` | Crawler extras + parsed fields | `[{k:"vDistrict", v:"BHIWANI"}, ...]` |

---

## 3. .NET Team O(1) Query — By AppealNo

```javascript
// Primary lookup — .NET team already has AppealNo:
db.revenue.find({
  vcourt: "REMP",
  AppealNo: "निगरानी-1041/2017/विदिशा/भू-रा."
})
// Hits: idx_appeal_lookup → <1ms → 1 document
```

No SHA256 computation needed. Just `vcourt` + `AppealNo`.

---

## 4. Dashboard Queries

### Today's Cause List
```javascript
db.revenue.find({
  court_instance_uid: "REMP_UJJAIN",
  is_active_in_latest_scrape: true
}).sort({ vItemNoNum: 1 })
// Hits: idx_daily_display → <5ms
```

### Case Timeline (All Dates)
```javascript
db.revenue.find({ case_uid: "<sha256>" })
// Hits: uq_case_uid → <1ms → arrCauselistDate has all dates
```

### Search by Dynamic Attribute
```javascript
db.revenue.find({
  vcourt: "REHR",
  attributes: { $elemMatch: { k: "vCase_id", v: "03807L2010432126" } }
})
// Hits: idx_dynamic_attributes → <3ms
```

### Multi-Bench Dashboard
```javascript
db.revenue.find({
  court_instance_uid: { $in: ["REMP_UJJAIN", "REMP_BHOPAL"] },
  is_active_in_latest_scrape: true
}).sort({ court_instance_uid: 1, vItemNoNum: 1 })
// Hits: idx_daily_display prefix → <15ms
```

---

## 5. Indexes (5 total)

| # | Name | Keys | Serves |
|---|------|------|--------|
| 1 | `uq_case_uid` | `{case_uid: 1}` unique partial | Every write (upsert filter) |
| 2 | `idx_case_timeline` | `{case_uid: 1, vCauselistDate: -1}` | Pre-fetch + case history |
| 3 | `idx_daily_display` | `{court_instance_uid: 1, vCauselistDate: 1, vItemNoNum: 1}` | Daily list + mark-inactive |
| 4 | `idx_dynamic_attributes` | `{vcourt: 1, "attributes.k": 1, "attributes.v": 1}` | Attribute search |
| 5 | `idx_appeal_lookup` | `{vcourt: 1, AppealNo: 1, vCauselistDate: -1}` | QA resilience + .NET lookup |

---

## 6. Pool Architecture

```
Per batch:  MongoClient → bulk_check → bulk_upsert → close
            < 1 second, maxPoolSize=10

Config:     maxPoolSize=10, minPoolSize=2, serverSelectionTimeoutMS=5000
```

Pool NEVER open during network scraping. Each batch has independent 5s timeout.

---

## 7. Performance

| Operation | Without Index | With Index | Speedup |
|-----------|--------------|------------|---------|
| Upsert one record | ~500ms (scan) | <1ms (B-tree) | 500× |
| Today's cause list | ~300ms | <5ms | 60× |
| Case lookup | ~200ms | <1ms | 200× |
| AppealNo search | ~400ms | <3ms | 130× |

---

## 8. What NOT to do

```
❌ Sort by vItemNo (string) → wrong order → use vItemNoNum
❌ Query vDistrict at top-level → it's empty for non-MP → use attributes array
❌ Use $nin / $ne in dashboard WHERE → unindexed scans → use is_active_in_latest_scrape
❌ Store numeric dropdown codes in UIDs → they change → all UIDs are text-based
```

---

## 9. UID Stability

All UIDs use **stable text** — never database IDs or dropdown codes:

| Stable | Unstable (not in UIDs) |
|--------|------------------------|
| `COURT_CODE` from `.env` | Dropdown codes (38, 7, 28) |
| `HearingLocation` from website | `CourtId` from JSON (3, 4, 5) |
| `Case No` / `AppealNo` from website | `CaseTypeId`, `DistrictId` |
| `vCase_id` from Haryana portal | JSON lookup table values |
