"""
Low-level MongoDB connector class wrapping PyMongo operations.
Provides context-managed connections, bulk read/write/delete with logging.

Usage (via `with` block — auto-closes on exit):
    with MongoDBConnector(uri, db_name, coll_name) as conn:
        records = conn.bulk_check({"vcourt": "REMP"})
        conn.bulk_upsert([(filter, update), ...])
        conn.bulk_update_many(filter, update)
"""

from typing import List, Tuple
from pymongo import MongoClient, UpdateOne
from components.logger.logger import CustomLogger
from .log_decorator import log_function_call
from config import Config

logger = CustomLogger()


class MongoDBConnector:
    """
    Context-managed wrapper around a single MongoDB collection.

    ── Lifecycle ──────────────────────────────────────────────
    __init__  → MongoClient created (connection pool established)
    __enter__ → returns self (no-op, client already connected)
    __exit__  → self.client.close() (pool teardown)

    All public methods log entry/exit via @log_function_call decorator.
    Any exception is caught, logged, and the method returns a safe default.
    """

    @log_function_call
    def __init__(self, uri: str, database_name: str, collection_name: str) -> None:
        """
        Initialize a PyMongo client and bind to the target collection.

        PyMongo uses a lazy connection pool under the hood — the actual
        TCP socket is opened on the first operation (find / insert / delete),
        not here. So even if the MongoDB server is unreachable, this
        constructor does NOT throw — the error surfaces later at I/O time.

        Args:
            uri: MongoDB connection string, e.g. "mongodb://10.60.1.154:27020/"
            database_name: The database to use (e.g. "casewatch")
            collection_name: The collection inside that database (e.g. "revenue")
        """
        self.client = MongoClient(
            uri,
            maxPoolSize=Config.MONGO_POOL_MAX,
            minPoolSize=Config.MONGO_POOL_MIN,
            serverSelectionTimeoutMS=Config.MONGO_TIMEOUT_MS,
        )
        self.db = self.client[database_name]
        self.collection = self.db[collection_name]

    @log_function_call
    def __enter__(self):
        """Context entry — simply return self; connection is already alive."""
        return self

    @log_function_call
    def bulk_check(self, query: dict) -> List[dict]:
        """
        Find all documents matching the given query filter.

        Returns the FULL resultset as a list (not a cursor), so for large
        collections this loads everything into memory at once. The caller
        is responsible for keeping the query selective enough.

        Args:
            query: PyMongo filter dict, e.g. {"vcourt": "REMP"}

        Returns:
            List of matching documents, or [] on failure.
            Each doc is a dict with MongoDB _id and all fields.
        """
        try:
            cursor = self.collection.find(query)
            existing_records = list(cursor)
            return existing_records
        except Exception as e:
            msg = f"Error occurred while checking records: {e}"
            print(msg)
            logger.error(msg)
            return []

    @log_function_call
    def bulk_upsert(self, operations: List[Tuple[dict, dict]]) -> bool:
        """
        Execute a list of UpdateOne upsert operations via bulk_write.

        Replaces the old delete+insert pattern.  Each operation is a
        (filter_dict, update_dict) pair.  MongoDB handles the insert-vs-update
        decision atomically — no index thrashing from delete+reinsert.

        The update_dict should use MongoDB operators ($set, $setOnInsert, …).

        Args:
            operations: List of (filter, update) tuples.

        Returns:
            True if all operations completed, False on error.
        """
        try:
            if operations:
                bulk_ops = [
                    UpdateOne(filter_d, update_d, upsert=True)
                    for filter_d, update_d in operations
                ]
                result = self.collection.bulk_write(bulk_ops)
                logger.info(
                    f"Bulk upsert: matched={result.matched_count}, "
                    f"upserted={result.upserted_count}, "
                    f"modified={result.modified_count}"
                )
                return True
            return False
        except Exception as e:
            msg = f"Error during bulk upsert: {e}"
            print(msg)
            logger.error(msg)
            return False

    @log_function_call
    def bulk_update_many(self, filter_dict: dict, update_dict: dict) -> bool:
        """
        Update many documents matching the given filter.

        Used for sweeping updates like marking records as inactive after
        a scrape run.

        Args:
            filter_dict: MongoDB query filter.
            update_dict: MongoDB update document (e.g. {"$set": {...}}).

        Returns:
            True if successful, False on error.
        """
        try:
            self.collection.update_many(filter_dict, update_dict)
            return True
        except Exception as e:
            msg = f"Error during bulk update_many: {e}"
            print(msg)
            logger.error(msg)
            return False

    @log_function_call
    def close_connection(self) -> None:
        """Explicitly close the underlying MongoClient connection pool."""
        self.client.close()

    @log_function_call
    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        """
        Context exit — close the MongoClient connection pool.

        This fires automatically when the `with` block ends, whether by
        normal completion or by exception. The three params (exc_type,
        exc_val, exc_tb) are received from Python's context manager protocol
        but deliberately ignored — we always close regardless.
        """
        self.client.close()
