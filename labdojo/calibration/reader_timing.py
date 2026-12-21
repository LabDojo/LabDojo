"""Reference fit for cumulative fixed-read times with no setup or queue delays."""

from math import fsum, isfinite, sqrt

from .reader_profile import checked_duration

__all__ = ["seconds_for_reads", "fit_seconds", "metrics"]


def _count(value):
    if type(value) is not int or not 1 <= value <= 96:
        raise ValueError("count must be an integer from 1 to 96")
    return value


def _parse_rows(rows):
    if not isinstance(rows, (list, tuple)) or not rows:
        raise ValueError("expected a nonempty list or tuple of timing records")
    for row in rows:
        if type(row) is not dict or row.keys() != {"count", "elapsed_s"}:
            raise ValueError("a record must contain only count and elapsed_s")
        seconds = row["elapsed_s"]
        if type(seconds) not in (int, float) or not 0 < seconds < float("inf"):
            raise ValueError("elapsed_s must be positive and finite")
        try:
            yield _count(row["count"]), float(seconds)
        except OverflowError as exc:
            raise ValueError("elapsed_s exceeds the floating-point range") from exc


def _sum(values):
    try:
        total = fsum(values)
    except OverflowError as exc:
        raise ValueError("timing aggregate overflow") from exc
    if not isfinite(total):
        raise ValueError("non-finite timing aggregate")
    return total


def seconds_for_reads(seconds_per_read: float, count: int) -> float:
    """Predict the total duration of count fixed-length read jobs."""
    return checked_duration(seconds_per_read) * _count(count)


def fit_seconds(rows) -> float:
    """Fit elapsed_s = count * seconds_per_read by least squares through the origin."""
    points = list(_parse_rows(rows))
    numerator = _sum(count * elapsed for count, elapsed in points)
    return checked_duration(numerator / sum(count * count for count, _ in points))


def metrics(rows, seconds_per_read: float) -> dict[str, float]:
    """Give each record equal weight. Signed bias is prediction minus observation."""
    rate = checked_duration(seconds_per_read)
    errors = [rate * count - elapsed for count, elapsed in _parse_rows(rows)]
    n = len(errors)
    return {
        "rmse_s": sqrt(_sum(e * e for e in errors) / n),
        "mae_s": _sum(map(abs, errors)) / n,
        "bias_s": _sum(errors) / n,
        "max_abs_s": max(map(abs, errors)),
    }
