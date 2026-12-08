"""Who speaks in each highlight, from Cortico's V2 API. `scripts/fetch_speakers.py` writes a
speakers file with `fetch`; `workspaces.load_speakers` loads it into the hosted database."""
from __future__ import annotations

import os
import threading
import time
from datetime import date
from pathlib import Path
from typing import Callable, Protocol

API = "https://api2.cortico.ai"
# Cortico's API allows about 120 requests a minute.
MIN_INTERVAL_SECONDS = 0.55
RETRY_STATUSES = (429, 500, 502, 503, 504)
ATTEMPTS = 6
KEY_NAME = "CORTICO_API_KEY"


class SpeakerFetchError(RuntimeError):
    pass


def failure_message(error: Exception, out: Path) -> str:
    """What fetch_speakers.py prints when a run stops: point at the speakers file only when
    one was written, because checkpoints come every 50 highlights."""
    if out.exists():
        return f"Error: {error}. What was fetched up to the last checkpoint is in {out}; run again to continue."
    return f"Error: {error}. Nothing was saved yet; run again once this is fixed."


class TranscriptClient(Protocol):
    def transcript(self, highlight_id: int) -> list[dict] | None:
        """The highlight's snippets, or None when Cortico has no such highlight."""


def main_speaker(snippets: list[dict]) -> tuple[str | None, list[str]]:
    """(the speaker shown on the card, every non-facilitator speaker in order of first
    appearance). The shown speaker is the non-facilitator who says the most words; when only
    facilitators speak, it is whichever of them says the most."""
    words: dict[str, int] = {}
    facilitator_words: dict[str, int] = {}
    for snippet in snippets:
        name = (snippet.get("speaker_name") or "").strip()
        if not name:
            continue
        count = len((snippet.get("content") or "").split())
        bucket = facilitator_words if snippet.get("is_facilitator") else words
        bucket[name] = bucket.get(name, 0) + count
    pool = words or facilitator_words
    # max keeps the first of equal counts, so a tie goes to whoever spoke first.
    speaker = max(pool, key=pool.get) if pool else None
    return speaker, list(words)


def highlight_ids(export: dict) -> list[int]:
    """The export's highlights less every id under `removed`, the same set load-cortico loads."""
    from .workspaces import _removed_ids

    removed = _removed_ids(export)
    return sorted(int(h["id"]) for h in export["highlights"] if int(h["id"]) not in removed)


def fetch(
    export: dict,
    client: TranscriptClient,
    existing: dict | None = None,
    checkpoint: Callable[[dict, int, int], None] | None = None,
    every: int = 50,
) -> dict:
    """The speakers file for the export's highlights. Highlights already in `existing` (an
    earlier, interrupted run's file) are kept and not asked again. `checkpoint(result, done,
    total)` gets the file so far after every `every` highlights and at the end."""
    found: dict[str, dict] = dict((existing or {}).get("highlights") or {})
    missing: list[int] = list((existing or {}).get("missing") or [])
    todo = [hid for hid in highlight_ids(export) if str(hid) not in found and hid not in missing]

    def result() -> dict:
        return {
            "source": f"Cortico V2 API ({API}): /v2/highlights/{{id}}/transcript",
            "project_id": export.get("project_id"),
            "fetched_on": date.today().isoformat(),
            "highlights": found,
            "missing": sorted(missing),
        }

    for done, hid in enumerate(todo, start=1):
        snippets = client.transcript(hid)
        if snippets is None:
            missing.append(hid)
        else:
            speaker, speakers = main_speaker(snippets)
            found[str(hid)] = {"speaker": speaker, "speakers": speakers}
        if checkpoint and (done % every == 0 or done == len(todo)):
            checkpoint(result(), done, len(todo))
    return result()


def read_key(env_files: list[Path]) -> str:
    """CORTICO_API_KEY from the environment, else the first env file that sets it. The value is
    never printed."""
    key = os.environ.get(KEY_NAME)
    for path in env_files:
        if key:
            break
        if path.exists():
            for line in path.read_text().splitlines():
                if line.startswith(f"{KEY_NAME}="):
                    key = line.split("=", 1)[1].strip().strip('"').strip("'")
                    break
    if not key:
        raise SpeakerFetchError(f"{KEY_NAME} is not set in the environment or {', '.join(map(str, env_files))}.")
    return key


class HttpTranscriptClient:
    """GET /v2/highlights/{id}/transcript with a bearer key, throttled to Cortico's rate limit
    and retried with backoff on 429 and 5xx."""

    def __init__(self, key: str, session=None, sleep: Callable[[float], None] = time.sleep) -> None:
        import requests

        self._key = key
        self._session = session or requests.Session()
        self._sleep = sleep
        self._lock = threading.Lock()
        self._next = 0.0

    def _throttle(self) -> None:
        with self._lock:
            now = time.monotonic()
            wait = self._next - now
            self._next = max(now, self._next) + MIN_INTERVAL_SECONDS
        if wait > 0:
            self._sleep(wait)

    def transcript(self, highlight_id: int) -> list[dict] | None:
        url = f"{API}/v2/highlights/{int(highlight_id)}/transcript"
        for attempt in range(ATTEMPTS):
            self._throttle()
            try:
                response = self._session.get(url, headers={"Authorization": f"Bearer {self._key}"}, timeout=60)
            except Exception as exc:  # network errors: retry like a 5xx
                if attempt == ATTEMPTS - 1:
                    raise SpeakerFetchError(f"highlight {highlight_id}: {type(exc).__name__}") from exc
                self._sleep(2**attempt)
                continue
            if response.status_code == 404:
                return None
            if response.status_code in RETRY_STATUSES and attempt < ATTEMPTS - 1:
                self._sleep(30 if response.status_code == 429 else 2**attempt)
                continue
            if response.status_code != 200:
                raise SpeakerFetchError(f"highlight {highlight_id}: HTTP {response.status_code}")
            return response.json().get("snippets") or []
        raise SpeakerFetchError(f"highlight {highlight_id}: no answer after {ATTEMPTS} attempts")
