"""One durable record per trial. Only the owner should be able to read the run directory."""

from contextlib import contextmanager
import os
from tempfile import NamedTemporaryFile

from .engine import Trial
from .task import canonical, parse


def save(directory, trial):
    record = trial.record()
    with NamedTemporaryFile("w", dir=directory, encoding="utf-8", delete=False) as tmp:
        tmp.write(canonical(record) + "\n")
        tmp.flush()
        os.fsync(tmp.fileno())
    os.replace(tmp.name, directory / "record.json")
    return record


def load(directory, trust=None, expected=None):
    return Trial.replay(parse((directory / "record.json").read_bytes()), trust, expected)


def create(directory, trial):
    directory.mkdir(mode=0o700, parents=True, exist_ok=False)
    save(directory, trial)


@contextmanager
def locked(directory, trust, *, create_trial=None):
    """Serialize writers on a stable file, not the replaced record inode."""
    if create_trial is not None:
        directory.mkdir(mode=0o700, parents=True, exist_ok=False)
    with (directory / ".lock").open("a+b") as handle:
        if os.name == "nt":
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        if create_trial is not None:
            save(directory, create_trial)
            yield create_trial
            return
        trial = load(directory, trust)
        before = len(trial.journal)
        yield trial
        if len(trial.journal) != before:
            save(directory, trial)
