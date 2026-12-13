"""Minimal GitHub REST client with an on-disk cache.

The cache matters for the benchmark: the same query always returns the same answer, so
before/after comparisons between agent variants are not polluted by GitHub changing
under us, and reruns are fast and free of rate limits.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path


def find_token() -> str | None:
    t = os.getenv("GITHUB_TOKEN") or os.getenv("GH_TOKEN")
    if t:
        return t
    try:
        return subprocess.check_output(["gh", "auth", "token"], text=True, stderr=subprocess.DEVNULL).strip() or None
    except (OSError, subprocess.CalledProcessError):
        return None


def snippet(text: str | None, n: int = 300) -> str:
    return re.sub(r"\s+", " ", text or "").strip()[:n]


class GitHub:
    def __init__(self, repo: str, cache_dir: Path = Path(".cache/github"), token: str | None = None,
                 min_search_interval: float = 2.2):
        self.repo = repo
        self.cache_dir = cache_dir
        self.token = token if token is not None else find_token()
        self.min_search_interval = min_search_interval
        self._last_search = 0.0
        cache_dir.mkdir(parents=True, exist_ok=True)

    def _get(self, path: str, params: dict | None = None) -> dict:
        url = "https://api.github.com" + path + ("?" + urllib.parse.urlencode(params) if params else "")
        cache = self.cache_dir / (hashlib.sha1(url.encode()).hexdigest() + ".json")
        if cache.exists():
            return json.loads(cache.read_text())
        if path.startswith("/search"):
            wait = self.min_search_interval - (time.monotonic() - self._last_search)
            if wait > 0:
                time.sleep(wait)
            self._last_search = time.monotonic()
        headers = {"Accept": "application/vnd.github+json", "User-Agent": "gyo-bench",
                   "X-GitHub-Api-Version": "2022-11-28"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        for attempt in range(4):
            try:
                with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=30) as r:
                    data = json.load(r)
                cache.write_text(json.dumps(data))
                return data
            except urllib.error.HTTPError as e:
                if e.code in (403, 429) and attempt < 3:
                    time.sleep(min(float(e.headers.get("Retry-After", 20)), 60))
                    continue
                raise RuntimeError(f"GitHub {e.code} for {path}") from e
        raise RuntimeError(f"GitHub rate limit for {path}")

    def preflight(self) -> str:
        """Fail fast when the token is bad. Without this a 401 only shows up as 'search failed' inside the agent's tools."""
        headers = {"Accept": "application/vnd.github+json", "User-Agent": "gyo-bench"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        try:
            with urllib.request.urlopen(urllib.request.Request("https://api.github.com/rate_limit", headers=headers),
                                        timeout=30) as r:
                data = json.load(r)
        except urllib.error.HTTPError as e:
            if e.code == 401:
                raise RuntimeError("GitHub answers 401: the token is invalid or expired. Fix it with `gh auth login`, "
                                   "and unset a stale GITHUB_TOKEN / GH_TOKEN if you have one.") from e
            raise RuntimeError(f"GitHub preflight failed: {e.code}") from e
        search = data["resources"]["search"]
        who = "with a token" if self.token else "WITHOUT a token (10 searches per minute at most)"
        return f"GitHub ok {who}; search quota {search['remaining']}/{search['limit']} per minute"

    # -- what the agent's tools need
    def search_issues(self, text: str, before_iso: str, limit: int = 8) -> list[dict]:
        q = f"repo:{self.repo} is:issue created:<{before_iso} {text}".strip()
        data = self._get("/search/issues", {"q": q, "per_page": min(max(limit, 1), 10)})
        return [self._brief(i) for i in data.get("items", [])]

    def get_issue(self, number: int) -> dict:
        i = self._get(f"/repos/{self.repo}/issues/{number}")
        return {**self._brief(i), "body": (i.get("body") or "")[:3000]}

    @staticmethod
    def _brief(i: dict) -> dict:
        return {
            "number": i["number"],
            "title": i["title"],
            "state": i["state"],
            "state_reason": i.get("state_reason"),
            "created_at": i["created_at"],
            "labels": [l["name"] for l in i.get("labels", [])],
            "snippet": snippet(i.get("body")),
            "is_pull_request": "pull_request" in i,
        }
