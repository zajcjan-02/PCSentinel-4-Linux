import math
import time


def valid_number(value, minimum=-math.inf, maximum=math.inf):
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and (not isinstance(value, float) or math.isfinite(value))
            and minimum <= value <= maximum)


def metric(value=None, unit='', status=None, detail='', at=None):
    if isinstance(value, float) and not math.isfinite(value):
        value = None
    return dict(value=value, unit=unit, status=status or ('ok' if value is not None else 'unavailable'),
                detail=detail, at=time.time() if at is None else at)


def fresh(reading, now=None, max_age=10):
    return bool(reading and reading.get('status') == 'ok' and reading.get('value') is not None
                and 0 <= (now if now is not None else time.time()) - reading.get('at', 0) <= max_age)


def mark_stale(value, now, max_age):
    if isinstance(value, dict):
        if 'status' in value and 'at' in value and value['status'] == 'ok' and not 0 <= now - value['at'] <= max_age:
            value['status'] = 'stale'
        for child in value.values():
            mark_stale(child, now, max_age)
    elif isinstance(value, list):
        for child in value:
            mark_stale(child, now, max_age)
