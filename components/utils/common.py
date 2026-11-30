"""
Shared utilities — court-agnostic. No state-specific logic.

  - File I/O helpers         → create_directory, move_file_live, move_file_local
  - Data serialization       → CustomJSONEncoder
  - Date helpers             → format_date
  - Party extraction         → extract_appres
"""

from datetime import date, datetime
import json
import os
import re
import shutil
from dateutil.parser import parse
from smb.SMBConnection import SMBConnection

from components.logger.logger import CustomLogger
from config import Config

logger = CustomLogger()


class CustomJSONEncoder(json.JSONEncoder):
    """
    Custom JSON encoder that handles datetime/date objects by converting
    them to ISO-format strings before serialization.

    Without this, json.dump() raises a TypeError on datetime/date values.
    """

    def default(self, obj):
        try:
            if isinstance(obj, (datetime, date)):
                return obj.isoformat()
            return super().default(obj)
        except Exception as e:
            print(f"Error json decode, {e}")


def format_date(date, day_first=True):
    """
    Parse a date string into a datetime object.

    Uses dateutil.parser.parse() which is very flexible — handles
    "16/06/2026", "2026-06-16", "16-06-2026", etc.

    Args:
        date: Raw date string from the scraped HTML.
        day_first: True for Indian format (DD/MM/YYYY). Default True.

    Returns:
        datetime object, or empty string if date is falsy.
    """
    return parse(date, dayfirst=day_first) if date else ""


def create_directory(path):
    """
    Create a directory at `path`. If it already exists, DELETE IT
    and recreate it fresh.

    ⚠️ DESTRUCTIVE: This calls shutil.rmtree(path) if the dir exists!
       Any existing files in that folder are wiped. Used for date-specific
       causelist folders where stale files from a previous failed run
       should be cleaned out.

    Args:
        path: Absolute or relative directory path.
    """
    if not os.path.exists(path):
        os.makedirs(path, exist_ok=True)
    else:
        shutil.rmtree(path)
        os.makedirs(path, exist_ok=True)


def extract_appres(applicant, respondent, data_dict, seperation="VS"):
    """
    Build the "Appres" field = "Applicant VS Respondent".

    Handles edge cases where one or both names are empty/missing.
    If neither has any word character, Appres is set to empty string.

    Args:
        applicant: Applicant name string (may be empty).
        respondent: Respondent name string (may be empty).
        data_dict: The record dict — mutated in-place with the "Appres" key.
        seperation: Separator string (default "VS").
    """
    if not applicant:
        applicant = ""
    if not respondent:
        respondent = ""
    applicant, respondent = applicant.strip(), respondent.strip()
    applicant_search, respodent_search = re.search(r"\w", applicant), re.search(r"\w", respondent)
    if applicant_search and respodent_search:
        data_dict["Appres"] = f"{applicant} {seperation} {respondent}"
    elif applicant_search:
        data_dict["Appres"] = applicant
    elif respodent_search:
        data_dict["Appres"] = respondent
    else:
        data_dict["Appres"] = ""


def move_file_local(f1, year):
    """
    Copy the saved HTML/JSON/CSV files from the local 'save/' folder
    to a remote SMB network share for offline backup.

    SMB credentials come from Config (loaded from .env). On re-run,
    existing files for the same date are deleted first, then replaced.

    Args:
        f1: Date folder name, e.g. "16.06.2026".
        year: Year string extracted from date, e.g. "2026".
    """
    c1 = None
    try:
        # ── Connect to the SMB share ─────────────────────────────────────
        c1 = SMBConnection(*Config.smb_local_conn(), use_ntlm_v2=True)
        local_share = Config.SMB_LOCAL_SHARE
        assert c1.connect(*Config.smb_local_addr())

        # ── Create remote directory hierarchy ────────────────────────────
        try:
            c1.createDirectory(local_share, Config.COURT_CODE)
        except Exception as e:
            pass
        try:
            c1.createDirectory(local_share, f"{Config.COURT_CODE}/{year}")
        except Exception:
            pass

        # ── Target remote directory: <share>/<COURT_CODE>/<year>/<date>/ ─
        remote_dir = os.path.join(Config.COURT_CODE, str(year), f1).replace(os.sep, "/")

        # ── Req 2: Delete old files if this date folder already exists ─
        #     listPath returns shared-file objects; deleteFiles removes
        #     individual files, then we recreate the directory clean.
        try:
            existing_items = c1.listPath(local_share, remote_dir)
            for item in existing_items:
                if not item.isDirectory:
                    c1.deleteFiles(
                        local_share,
                        f"{remote_dir}/{item.filename}"
                    )
        except Exception:
            pass  # Directory doesn't exist yet — that's fine

        try:
            c1.createDirectory(local_share, remote_dir)
        except Exception:
            pass

        # ── Copy all files from DATA_DIR, preserving directory structure ──
        for root, _dirs, files in os.walk(Config.DATA_DIR):
            for fname in files:
                src_path = os.path.join(root, fname)
                rel_path = os.path.relpath(src_path, Config.DATA_DIR)
                remote_parent = os.path.dirname(rel_path)
                # ensure each subdirectory exists on the SMB share
                if remote_parent:
                    parts = remote_parent.replace(os.sep, "/").split("/")
                    for depth in range(1, len(parts) + 1):
                        try:
                            c1.createDirectory(
                                local_share,
                                "/".join(parts[:depth]),
                            )
                        except Exception:
                            pass
                # Normalise path separators for SMB (always forward slashes)
                smb_rel_path = rel_path.replace(os.sep, "/")
                with open(src_path, "rb") as f:
                    c1.storeFile(local_share, smb_rel_path, f)

        c1.close()
    except Exception as e:
        logger.error(f'Error: {e}  Error type: ')
        if c1 is not None:
            c1.close()


def move_file_live(f1, year):
    """
    Copy the saved HTML files to a "live" SMB share (used by the
    front-end / portal to display today's causelist).

    On re-run for the same date: existing files in the remote folder
    are deleted first, then new files are stored. This ensures a clean
    replacement — no stale files from previous runs remain.

    This is called BEFORE inserting into MongoDB, so even if the
    DB write fails, the HTML files are already on the live share.

    Returns True on success, False on failure (caller decides whether
    to proceed with DB insertion).

    Args:
        f1: Date folder name, e.g. "16.06.2026".
        year: Year string, e.g. "2026".

    Returns:
        bool — True if all files were copied successfully.
    """
    c1 = None
    try:
        # ── Connect to the live SMB share ────────────────────────────────
        c1 = SMBConnection(*Config.smb_live_conn(), use_ntlm_v2=True)
        live_share = Config.SMB_LIVE_SHARE
        assert c1.connect(*Config.smb_live_addr())

        # ── Create / ensure parent directories ───────────────────────────
        try:
            c1.createDirectory(live_share, Config.COURT_CODE)
        except Exception as e:
            pass
        try:
            c1.createDirectory(live_share, f"{Config.COURT_CODE}/{year}")
        except Exception:
            pass

        # ── Target remote directory: <share>/<COURT_CODE>/<year>/<date>/ ─
        remote_dir = os.path.join(Config.COURT_CODE, str(year), f1).replace(os.sep, "/")

        # ── Delete old files if this date folder already exists ──────────
        try:
            existing_items = c1.listPath(live_share, remote_dir)
            for item in existing_items:
                if not item.isDirectory:
                    c1.deleteFiles(
                        live_share,
                        f"{remote_dir}/{item.filename}"
                    )
        except Exception:
            pass  # Directory doesn't exist yet — that's fine

        try:
            c1.createDirectory(live_share, remote_dir)
        except Exception:
            pass

        # ── Copy all files from DATA_DIR, preserving directory structure ──
        for root, _dirs, files in os.walk(Config.DATA_DIR):
            for fname in files:
                src_path = os.path.join(root, fname)
                rel_path = os.path.relpath(src_path, Config.DATA_DIR)
                remote_parent = os.path.dirname(rel_path)
                if remote_parent:
                    parts = remote_parent.replace(os.sep, "/").split("/")
                    for depth in range(1, len(parts) + 1):
                        try:
                            c1.createDirectory(
                                live_share,
                                "/".join(parts[:depth]),
                            )
                        except Exception:
                            pass
                # Normalise path separators for SMB (always forward slashes)
                smb_rel_path = rel_path.replace(os.sep, "/")
                with open(src_path, "rb") as f:
                    c1.storeFile(live_share, smb_rel_path, f)

        c1.close()
        return True
    except Exception as e:
        logger.error(f'Error: {e}  Error type: ')
        if c1 is not None:
            c1.close()
        return False


