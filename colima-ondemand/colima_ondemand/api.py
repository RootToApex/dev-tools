import collections
import email.utils
import re
import time
import urllib.parse


class Unknown(Exception):
    pass


class APIUnavailable(Unknown):
    pass


ROOT = "/repos/RootToApex/sample-app-2/actions"


class GitHub:
    def __init__(self, transport, clock=time):
        self.transport, self.clock = transport, clock
        self.requests = collections.deque()
        self.blocked_until = 0
        self.remaining = None
        self.backoff = 60
        self.checkpoint = lambda: None

    def save_budget(self):
        try:
            self.checkpoint()
        except Exception:
            raise Unknown("budget_write_failed") from None

    def request(self, path):
        now = self.clock.monotonic()
        while self.requests and self.requests[0] <= now - 3600:
            self.requests.popleft()
        if now < self.blocked_until or len(self.requests) >= 3500:
            raise Unknown("rate_deferred")
        self.requests.append(now)
        self.save_budget()  # Reserve before HTTP, including unsuccessful requests.
        try:
            status, headers, data = self.transport(path)
            headers = {k.lower(): v for k, v in headers.items()}
            self.remaining = int(headers["x-ratelimit-remaining"]) if "x-ratelimit-remaining" in headers else self.remaining
            if status in (403, 429) or self.remaining == 0:
                delays = [self.backoff]
                if "retry-after" in headers:
                    try:
                        delays.append(float(headers["retry-after"]))
                    except ValueError:
                        delays.append(email.utils.parsedate_to_datetime(headers["retry-after"]).timestamp() - self.clock.time())
                if "x-ratelimit-reset" in headers:
                    delays.append(float(headers["x-ratelimit-reset"]) - self.clock.time())
                self.blocked_until = now + max(delays)
                self.backoff = min(self.backoff * 2, 3600)
            self.save_budget()
            if status != 200:
                raise Unknown("http_" + str(status))
            if self.remaining is not None and self.remaining < 1000:
                self.blocked_until = max(self.blocked_until, now + 60)
            return headers, data
        except Unknown:
            raise
        except Exception:
            raise Unknown("invalid_response") from None

    def pages(self, path, key, capped=False):
        result, visited, total = {}, set(), None
        while path:
            if path in visited:
                raise Unknown("pagination_loop")
            visited.add(path)
            headers, data = self.request(path)
            if not isinstance(data, dict) or not isinstance(data.get(key), list):
                raise Unknown("invalid_page")
            count = data.get("total_count")
            if type(count) is not int or count < 0 or (capped and count >= 1000):
                raise Unknown("incomplete_page")
            if total is not None and total != count:
                raise Unknown("page_changed")
            total = count
            for item in data[key]:
                if not isinstance(item, dict) or type(item.get("id")) is not int:
                    raise Unknown("invalid_item")
                if item["id"] in result:
                    raise Unknown("duplicate_page_item")
                result[item["id"]] = item
            next_links = re.findall(r'<([^>]+)>;\s*rel="next"', headers.get("link", ""))
            path = None
            if next_links:
                if len(next_links) != 1:
                    raise Unknown("invalid_link")
                parsed = urllib.parse.urlsplit(next_links[0])
                if parsed.scheme != "https" or parsed.netloc != "api.github.com" or not parsed.path.startswith(ROOT + "/"):
                    raise Unknown("unsafe_link")
                path = parsed.path + "?" + parsed.query
        if total != len(result):
            raise Unknown("missing_page")
        return list(result.values())

    def snapshot(self):
        begun = self.clock.monotonic()
        try:
            runs, jobs = {}, {}
            for status in ("queued", "in_progress", "requested", "waiting", "pending"):
                path = ROOT + "/runs?status=" + status + "&per_page=100"
                for run in self.pages(path, "workflow_runs", capped=True):
                    if type(run.get("run_attempt")) is not int or run["run_attempt"] < 1:
                        raise Unknown("invalid_attempt")
                    old = runs.get(run["id"])
                    if old and old["run_attempt"] != run["run_attempt"]:
                        raise Unknown("attempt_changed")
                    runs[run["id"]] = run
            for run in runs.values():
                if run.get("status") == "completed":
                    continue
                prefix = ROOT + "/runs/" + str(run["id"])
                for job in self.pages(prefix + "/attempts/" + str(run["run_attempt"]) + "/jobs?per_page=100", "jobs"):
                    labels = job.get("labels")
                    if not isinstance(labels, list) or not all(isinstance(label, str) for label in labels):
                        raise Unknown("invalid_labels")
                    if {"self-hosted", "linux"} <= {label.lower() for label in labels}:
                        if job.get("status") not in ("queued", "in_progress", "completed", "waiting", "pending"):
                            raise Unknown("invalid_job_status")
                        jobs[(run["id"], run["run_attempt"], job["id"])] = dict(job, run_id=run["id"], run_attempt=run["run_attempt"])
                _, latest = self.request(prefix)
                if latest.get("run_attempt") != run["run_attempt"]:
                    raise Unknown("attempt_changed")
            if self.clock.monotonic() - begun > 30:
                raise Unknown("poll_overrun")
            values = list(jobs.values())
            self.backoff = 60
            return {"q": sum(j["status"] == "queued" for j in values),
                    "i": sum(j["status"] == "in_progress" for j in values),
                    "jobs": values, "rate_remaining": self.remaining}
        except Unknown:
            raise
        except Exception:
            raise Unknown("invalid_snapshot") from None
