"""Online SQLite snapshot and validated, non-overwriting restore."""

from contextlib import closing
from hashlib import file_digest, sha256
import os
from pathlib import Path
import sqlite3
from tempfile import NamedTemporaryFile

from .contracts import Failure
from .dense import default_cache
from .storage import BUSY_SECONDS, SCHEMA_VERSION, has_t08_columns, migrate


def verify_snapshot(db):
    if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise Failure("backup","database_integrity_failed")
    if db.execute("PRAGMA foreign_key_check").fetchone():
        raise Failure("backup","database_foreign_keys_failed")
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version not in (0,1,SCHEMA_VERSION) or not has_t08_columns(db):
        raise Failure("backup","catalog_schema_unsupported")
    if version>0 and db.execute("""
        SELECT 1 FROM documents d LEFT JOIN document_catalog c USING(document_id)
        WHERE c.document_id IS NULL LIMIT 1
        """).fetchone():
        raise Failure("backup","catalog_incomplete")
    return version


def verify_originals(db, stage):
    """Every stored original still has the SHA-256 recorded as its version (2026-12-08).

    SQLite's integrity check does not cover what a blob holds, so a damaged original was reported "ready" and
    carried into every later backup. The failure names the document (`document_id`).
    """
    for document_id, version, original in db.execute(
            "SELECT document_id,version,original FROM documents ORDER BY document_id"):
        if not isinstance(original, bytes) or sha256(original).hexdigest() != version:
            error = Failure(stage,"original_digest_mismatch")
            error.document_id = document_id
            raise error


def _online_copy(source: Path, folder: Path) -> Path:
    """A consistent copy of a SQLite file, taken with the online backup API into a new file in `folder`."""
    with NamedTemporaryFile(dir=folder,suffix=".sqlite3",delete=False) as slot:
        temp = Path(slot.name)
    try:
        with closing(sqlite3.connect(source.resolve().as_uri()+"?mode=ro",uri=True,timeout=BUSY_SECONDS)) as origin:
            with closing(sqlite3.connect(temp)) as copy:
                origin.backup(copy)
    except BaseException:
        temp.unlink(missing_ok=True)
        raise
    return temp


def _vector_copy(source: Path, folder: Path, stage) -> Path:
    try:
        temp = _online_copy(source, folder)
    except (OSError,sqlite3.Error) as error:
        raise Failure(stage,"vector_cache_copy_failed") from error
    try:
        with closing(sqlite3.connect(temp)) as copy:
            sound = copy.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
    except sqlite3.Error:
        sound = False
    if not sound:
        temp.unlink(missing_ok=True)
        raise Failure(stage,"vector_cache_copy_failed")
    return temp


def _place(temp: Path, target: Path) -> None:
    if os.name=="nt":
        os.rename(temp,target)
    else:
        os.link(temp,target)


def copy_catalog(source: Path, target: Path, *, restore=False):
    stage = "restore" if restore else "backup"
    # 2026-12-08: the vector cache at its default place beside the catalog (dense.default_cache) goes with it, so a
    # restored catalog does not silently answer with the word search until every page is embedded again. It holds
    # hashed keys and vectors only. A cache kept elsewhere (--dense-cache, RH_DENSE_CACHE) is not looked for:
    # "vector_cache" in the result says whether one was copied.
    vectors, vectors_target = default_cache(source), default_cache(target)
    carried = vectors.is_file()
    siblings = (target, *(target.with_name(target.name+suffix) for suffix in ("-journal","-wal","-shm")),
                *((vectors_target,) if carried else ()))
    if any(path.exists() or path.is_symlink() for path in siblings):
        raise Failure(stage,"output_exists")
    folder = target.absolute().parent
    temp = vectors_temp = placed = None
    try:
        temp = _online_copy(source, folder)
        with closing(sqlite3.connect(temp)) as snapshot:
            source_schema = verify_snapshot(snapshot)
            verify_originals(snapshot, stage)
            if restore:
                snapshot.execute("PRAGMA foreign_keys=ON")
                migrate(snapshot)
            target_schema = verify_snapshot(snapshot)
        if carried:
            vectors_temp = _vector_copy(vectors, folder, stage)
        with temp.open("rb") as file:
            digest = file_digest(file,"sha256").hexdigest()
        if vectors_temp is not None:
            _place(vectors_temp, vectors_target)
            placed = vectors_target
        _place(temp, target)
        placed = None
    except FileExistsError as error:
        raise Failure(stage,"output_exists") from error
    except (OSError,sqlite3.Error) as error:
        raise Failure(stage,"catalog_copy_failed") from error
    finally:
        # `placed` is still set only when the catalog could not be put in place after its vectors were.
        for path in (temp, vectors_temp, placed):
            if path is not None:
                path.unlink(missing_ok=True)
    return {"status":"ready","source_schema":source_schema,"schema":target_schema,"sha256":digest,
            "vector_cache":"copied" if carried else "absent"}
