import importlib
import os
from datetime import datetime, timedelta
import time
from config import Config
from components.database.db_handlers import (
    db_insertion_updation, ensure_indexes, get_courtid, get_lookup_mappings
)
from components.logger.logger import CustomLogger
from components.utils.common import create_directory, move_file_live, move_file_local
from components.utils.utils import data_preparation, save_file


logger = CustomLogger()
logger.configure_logger()


def runMain(courtid) -> None:
    """
    Downloads the causelist for a range of dates and stores the data in MongoDB.

    All configuration is read from Config (loaded from .env), so no
    config dict needs to be threaded through the call chain.
    """
    date_range_count = Config.CAUSELIST_DATE_RANGE
    date_range = range(date_range_count)

    # ── RUN_SPECIFIC_DATES is set via environment variable ──────────────
    #     Set RUN_SPECIFIC_DATES=true in .env and provide START_DATE / END_DATE
    run_specific = os.getenv("RUN_SPECIFIC_DATES", "").lower() in ("true", "1", "yes")
    if run_specific:
        start_str = os.getenv("CAUSELIST_START_DATE", "")
        end_str = os.getenv("CAUSELIST_END_DATE", "")
        if start_str and end_str:
            start_date = datetime.strptime(start_str, "%d/%m/%Y")
            end_date = datetime.strptime(end_str, "%d/%m/%Y")
            date_range = []
            current_date = start_date
            while current_date <= end_date:
                date_range.append(current_date)
                current_date += timedelta(days=1)

    os.makedirs(Config.DATA_DIR, exist_ok=True)

    # ── Dynamically import the court's crawler module ────────────────────
    #     Config.SCRAPER_MODULE = "courts.remp" | "courts.haryana" | ...
    #     Set once in courts/<court>.env — no code change needed per court.
    crawler_module = importlib.import_module(Config.SCRAPER_MODULE)
    retrieve_district_court_data = crawler_module.retrieve_district_court_data
    logger.info(f"Loaded crawler: {Config.SCRAPER_MODULE}")

    # ── Query lookup mappings ONCE before the date loop ──────────────────
    case_type_map, district_map, appeal_type_map = get_lookup_mappings()

    for index, _ in enumerate(date_range):
        try:
            now_UTC = datetime.now()

            if now_UTC.hour > 11:
                causelist_date = (datetime.now() + timedelta(days=index + 1)).strftime('%d/%m/%Y')
            else:
                causelist_date = (datetime.now() + timedelta(days=index)).strftime('%d/%m/%Y')

            if run_specific:
                causelist_date = _.strftime('%d/%m/%Y')

            date1 = datetime.strftime(
                datetime.strptime(causelist_date, "%d/%m/%Y"), "%d.%m.%Y"
            )

            CAUSELIST_DATE_DIRECTORY_PATH = os.path.join(
                os.getcwd(), Config.DATA_DIR,
                Config.COURT_CODE,
                date1.split(".")[-1],
                date1,
            )
            create_directory(CAUSELIST_DATE_DIRECTORY_PATH)

            batches = retrieve_district_court_data(
                causelist_date,
                date1,
                CAUSELIST_DATE_DIRECTORY_PATH
            )

            # Each batch = one court-MHT. Process immediately.
            all_prepared = []
            for batch in batches:
                if not batch:
                    continue
                prepared = data_preparation(
                    batch, courtid,
                    case_type_map, district_map, appeal_type_map,
                )
                if not prepared:
                    continue
                # Pre-mark inactive → upsert (reactivates today's cases)
                db_insertion_updation(prepared)
                # JSON + CSV on disk (arrCauselistDate now populated)
                save_file(CAUSELIST_DATE_DIRECTORY_PATH, prepared)
                all_prepared.extend(prepared)

            if all_prepared:
                move_success = move_file_live(date1, date1.split(".")[-1])
                if move_success:
                    move_file_local(date1, date1.split(".")[-1])
                else:
                    logger.error("Error in moving files to live, data not inserted")
            else:
                import shutil
                if os.path.exists(CAUSELIST_DATE_DIRECTORY_PATH):
                    shutil.rmtree(CAUSELIST_DATE_DIRECTORY_PATH)
                    logger.info(
                        f"No data for date [{causelist_date}], "
                        f"folder removed: {CAUSELIST_DATE_DIRECTORY_PATH}"
                    )

            logger.info(f"COMPLETED FOR DATE [{causelist_date}]")
        except Exception:
            logger.error(f"Error while processing for date: {causelist_date}")


def main_loop():
    """
    Main loop that repeatedly runs the causelist processing task.
    All configuration comes from Config (loaded from .env).
    """
    global logger
    RUN_COUNT = 0
    current_date = datetime.now().date()

    if not Config.COURT_CODE:
        logger.error("COURT_CODE is empty. Check $env:COURT is set to a valid court directory.")
        return
    if not Config.COLL_MAIN:
        logger.error("COLL_MAIN is empty. Check courts/<COURT>/.env exists.")
        return

    courtid = get_courtid()
    ensure_indexes()
    run_specific = os.getenv("RUN_SPECIFIC_DATES", "").lower() in ("true", "1", "yes")

    while True:
        try:
            now = datetime.now()
            if now.date() != current_date:
                current_date = now.date()
                logger = CustomLogger()
                logger.configure_logger()
            RUN_COUNT += 1

            logger.info(
                f"SCRIPT STARTED HERE, RUNNING COUNT [{RUN_COUNT}] "
                f"AT TIME [{datetime.now()}]"
            )
            start_time = time.time()

            runMain(courtid)

            end_time = time.time()
            logger.info(
                f"SCRIPT COMPLETE HERE FOR RUNNING COUNT [{RUN_COUNT}] "
                f"AT TIME [{datetime.now()}].   |   "
                f"Time taken: {end_time - start_time} \nSCRIPT WAIT FOR "
                f"{Config.SCRIPT_WAIT_TIME // 60} MINUTES!!!"
            )

            if run_specific:
                break

            time.sleep(Config.SCRIPT_WAIT_TIME)
        except KeyboardInterrupt:
            raise
        except Exception:
            logger.error("Error occurred in main file")


if __name__ == "__main__":
    main_loop()
