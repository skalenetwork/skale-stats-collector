import logging
import time
from peewee import SqliteDatabase
from src import DB_FILE_PATH

logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO)

DUPLICATE_INDEX = 'userstats_schain_name_date_address'
UNIQUE_COLUMNS = ['schain_name', 'date', 'address']

# secure_delete is on in the Debian and Ubuntu builds of SQLite: DROP INDEX would then overwrite
# every freed page, writing the whole index once more through the WAL
db = SqliteDatabase(DB_FILE_PATH, pragmas={
    'secure_delete': 0,
    'journal_size_limit': 64 * 1024 * 1024,
})


def has_unique_constraint():
    """True if userstats has its own UNIQUE (schain_name, date, address) table constraint."""
    for _, name, unique, origin, _ in db.execute_sql('PRAGMA index_list(userstats)'):
        if unique and origin == 'u':
            columns = [row[2] for row in db.execute_sql(f'PRAGMA index_info("{name}")')]
            if columns == UNIQUE_COLUMNS:
                return True
    return False


def run():
    logger.info('Running migration: 002_drop_duplicate_userstats_index')
    if not has_unique_constraint():
        logger.error(f'userstats has no UNIQUE ({", ".join(UNIQUE_COLUMNS)}) constraint, '
                     f'so {DUPLICATE_INDEX} is its only unique index: keeping it')
        return

    started = time.monotonic()
    logger.info(f'Dropping {DUPLICATE_INDEX}, the table constraint keeps the same rule')
    db.execute_sql(f'DROP INDEX IF EXISTS {DUPLICATE_INDEX};')
    db.execute_sql('PRAGMA wal_checkpoint(TRUNCATE);')
    logger.info(f'Index dropped in {time.monotonic() - started:.0f} s')

    logger.info('Migration 002_drop_duplicate_userstats_index completed successfully. '
                'The freed pages stay in the file until a VACUUM.')


if __name__ == '__main__':
    run()
