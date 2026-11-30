"""
Court crawlers — one module per state revenue court.

Adding a new court (e.g. Rajasthan):
    1. Copy  courts/haryana.env  →  courts/rajasthan.env
       Edit court code, collections, dedup fields, dates.

    2. Create  courts/rajasthan.py  with:
           def retrieve_district_court_data(
               date: str,              # DD/MM/YYYY
               date1: str,             # DD.MM.YYYY
               directory_path: str     # save/<date>/
           ) -> list[list[dict]]:

       Return a list of batches — each inner list is one court/MHT file.
       Each returned dict must have:
           Item No, Case No, Applicant, Respondent, HearingDate,
           Bench Type, Bench, HearingLocation, file_name

       Single-court states (like MP) return one batch: [batch].
       Multi-court states (like Haryana) return many: [batch1, batch2, ...].

    3. Run:  $env:COURT="rajasthan"; python main.py  (or: COURT=rajasthan python main.py on Linux)

That's it. The rest of the pipeline (data preparation, MongoDB insertion,
SMB copy, CSV/JSON export) is shared and config-driven.
"""