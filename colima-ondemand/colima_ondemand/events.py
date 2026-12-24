import datetime as dt
import json
import math
import os
import time
from zoneinfo import ZoneInfo

from .runtime import atomic_json


KST = ZoneInfo("Asia/Seoul")
FIELDS = {"event", "state", "reason", "q", "i", "worker", "rate_remaining",
          "boot_seconds", "delay_seconds", "cold", "error", "attempt", "known", "running", "target_day"}
# Consecutive VM observations bound the on/off/unknown intervals.
OBSERVATIONS = ("snapshot", "error", "start_requested", "stop_requested", "start_completed", "stop_completed")


def day(epoch):
    return dt.datetime.fromtimestamp(epoch, KST).date().isoformat()


def blank():
    return {"on_seconds": 0, "off_seconds": 0, "unknown_seconds": 0,
            "starts": 0, "restarts": 0, "target_jobs": 0, "cold_first_jobs": 0,
            "over_90": 0, "delays": []}


def finish(value):
    result = dict(value)
    delays = sorted(result.pop("delays"))
    if delays:
        index = (len(delays) - 1) * 0.9
        low, high = math.floor(index), math.ceil(index)
        result["first_job_p90"] = delays[low] + (delays[high] - delays[low]) * (index - low)
    else:
        result["first_job_p90"] = None
    result["cold_first_job_ratio"] = result["cold_first_jobs"] / result["target_jobs"] if result["target_jobs"] else None
    return result


def read(path):
    records, invalid = [], 0
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            try:
                record = json.loads(line)
                if not isinstance(record.get("epoch"), (float, int)):
                    raise ValueError
                records.append(record)
            except (ValueError, TypeError, AttributeError):
                invalid += 1
    return records, invalid


def collect(directory, begin=None, end=None):
    records, invalid = [], 0
    for path in sorted(directory.glob("events-*.jsonl")):
        values, broken = read(path)
        records += values
        invalid += broken
    return aggregate(records, begin, end), invalid


def aggregate(records, begin=None, end=None):
    # File order preserves clock reversals instead of hiding them by sorting.
    days = {}
    previous = None
    for event in records:
        epoch = event["epoch"]
        key = day(epoch)
        current = days.setdefault(key, blank())
        included = (begin is None or epoch >= begin) and (end is None or epoch < end)
        if included:
            metric = days.setdefault(event.get("target_day", key), blank())
            if event["event"] == "start_completed":
                current["starts"] += 1
                current["restarts"] += 1
            elif event["event"] == "target_job":
                metric["target_jobs"] += 1
            elif event["event"] == "first_job":
                metric["cold_first_jobs"] += int(event.get("cold", False))
                metric["delays"].append(event["delay_seconds"])
                metric["over_90"] += int(event["delay_seconds"] > 90)
        if event["event"] in OBSERVATIONS:
            if previous:
                left = max(previous["epoch"], begin) if begin is not None else previous["epoch"]
                right = min(epoch, end) if end is not None else epoch
                elapsed = epoch - previous["epoch"]
                mode = "unknown"
                if 0 <= elapsed <= 60 and previous.get("known"):
                    mode = "on" if previous.get("running") else "off"
                while left < right:
                    date = dt.datetime.fromtimestamp(left, KST).date()
                    midnight = dt.datetime.combine(date + dt.timedelta(days=1), dt.time(), KST).timestamp()
                    edge = min(right, midnight)
                    days.setdefault(date.isoformat(), blank())[mode + "_seconds"] += edge - left
                    left = edge
            previous = event
    return days


def affected(directory, key, target_day):
    """Recount only the days an event appended to `key` can change.

    Those start at the day of the preceding observation (its interval may now end at
    this event) or at an earlier target_day. One more observed day is read so that the
    interval entering the first recounted day is complete. Newer files are read too:
    they exist only after the clock went back.
    """
    since, chunks, invalid = None, [], {}
    for path in sorted(directory.glob("events-*.jsonl"), reverse=True):
        date = path.stem[len("events-"):]
        records, invalid[date] = read(path)
        chunks.append(records)
        if date < key and any(record.get("event") in OBSERVATIONS for record in records):
            if since is None:
                since = min(date, target_day)
            if date < since:
                break
    since = since or min(key, target_day)
    days = aggregate([record for records in reversed(chunks) for record in records])
    return {date: dict(finish(value), malformed_events=invalid.get(date, 0))
            for date, value in days.items() if date >= since}


class Events:
    def __init__(self, directory, clock=time):
        self.directory, self.clock = directory, clock

    def __call__(self, value):
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        epoch = self.clock.time()
        record = {k: v for k, v in value.items() if k in FIELDS}
        record.update(epoch=epoch, time=dt.datetime.fromtimestamp(epoch, KST).isoformat())
        key = day(epoch)
        path = self.directory / ("events-" + key + ".jsonl")
        fd = os.open(path, os.O_APPEND | os.O_CREAT | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as stream:
            stream.write(json.dumps(record, ensure_ascii=False) + "\n")
            stream.flush()
        for date, value in affected(self.directory, key, record.get("target_day", key)).items():
            atomic_json(self.directory / ("summary-" + date + ".json"), value)


def report(directory, days=14, now=None):
    if days < 1:
        raise ValueError("days_must_be_positive")
    now = time.time() if now is None else now
    # Includes today's partial day and the previous days-1 KST calendar days.
    today = dt.datetime.fromtimestamp(now, KST).date()
    begin = dt.datetime.combine(today - dt.timedelta(days=days - 1), dt.time(), KST).timestamp()
    values, invalid = collect(directory, begin, now + 0.001)
    total = blank()
    daily = {}
    for date, value in values.items():
        if date < day(begin) or date > day(now):
            continue
        daily[date] = finish(value)
        for field in total:
            total[field] += value[field]
    return dict(finish(total), days=days, daily=daily, malformed_events=invalid,
                coverage="observed_intervals_only; gaps_over_60s_are_unknown")
