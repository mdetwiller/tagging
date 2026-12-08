from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.services import speakers

FIXTURES = Path(__file__).parent / "fixtures"


def _export() -> dict:
    return json.loads((FIXTURES / "highlights_small.json").read_text())


def _snippet(name: str, content: str, facilitator: bool = False) -> dict:
    return {"speaker_name": name, "content": content, "is_facilitator": facilitator}


def test_main_speaker_is_the_non_facilitator_with_most_words():
    snippets = [
        _snippet("Facilitator Fay", "so tell us more about that please and take your time", True),
        _snippet("Ana", "we moved here"),
        _snippet("Ben", "my aunt was already in the neighborhood and helped us"),
        _snippet("Ana", "yes"),
    ]
    assert speakers.main_speaker(snippets) == ("Ben", ["Ana", "Ben"])


def test_main_speaker_falls_back_to_a_facilitator_and_ties_go_to_the_first():
    assert speakers.main_speaker([_snippet("Fay", "welcome everyone", True)]) == ("Fay", [])
    assert speakers.main_speaker([_snippet("Ana", "one two"), _snippet("Ben", "three four")]) == ("Ana", ["Ana", "Ben"])
    assert speakers.main_speaker([_snippet("", "no name"), {"content": "none"}]) == (None, [])
    assert speakers.main_speaker([]) == (None, [])


def test_highlight_ids_leave_out_removed():
    assert speakers.highlight_ids(_export()) == [9001, 9002, 9004, 9005]


class FakeClient:
    def __init__(self, answers: dict[int, list[dict] | None]):
        self.answers = answers
        self.asked: list[int] = []

    def transcript(self, highlight_id: int):
        self.asked.append(highlight_id)
        return self.answers[highlight_id]


def test_fetch_records_speakers_and_missing_and_checkpoints():
    client = FakeClient(
        {
            9001: [_snippet("Ana", "we started a seed library")],
            9002: [_snippet("Fay", "what changed", True)],
            9004: None,
            9005: [],
        }
    )
    checkpoints = []
    result = speakers.fetch(_export(), client, checkpoint=lambda r, d, t: checkpoints.append((d, t)), every=2)
    assert client.asked == [9001, 9002, 9004, 9005]
    assert result["highlights"] == {
        "9001": {"speaker": "Ana", "speakers": ["Ana"]},
        "9002": {"speaker": "Fay", "speakers": []},
        "9005": {"speaker": None, "speakers": []},
    }
    assert result["missing"] == [9004]
    assert result["project_id"] == 999
    assert checkpoints == [(2, 4), (4, 4)]


def test_fetch_resumes_from_an_earlier_file():
    earlier = {"highlights": {"9001": {"speaker": "Ana", "speakers": ["Ana"]}}, "missing": [9004]}
    client = FakeClient({9002: [_snippet("Ben", "hello")], 9005: [_snippet("Cy", "hi")]})
    result = speakers.fetch(_export(), client, earlier)
    assert client.asked == [9002, 9005]
    assert set(result["highlights"]) == {"9001", "9002", "9005"}
    assert result["missing"] == [9004]


class FakeResponse:
    def __init__(self, status: int, body: dict | None = None):
        self.status_code = status
        self._body = body or {}

    def json(self):
        return self._body


class FakeSession:
    def __init__(self, responses: list):
        self.responses = responses
        self.calls: list[tuple[str, dict]] = []

    def get(self, url, headers, timeout):
        self.calls.append((url, headers))
        answer = self.responses.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def test_http_client_retries_then_reads_snippets():
    session = FakeSession(
        [FakeResponse(429), ConnectionError("reset"), FakeResponse(200, {"snippets": [_snippet("Ana", "hi")]})]
    )
    sleeps: list[float] = []
    client = speakers.HttpTranscriptClient("test-key", session=session, sleep=sleeps.append)
    assert client.transcript(9001) == [_snippet("Ana", "hi")]
    assert [url for url, _ in session.calls] == ["https://api2.cortico.ai/v2/highlights/9001/transcript"] * 3
    assert session.calls[0][1] == {"Authorization": "Bearer test-key"}
    assert 30 in sleeps


def test_http_client_404_is_missing_and_other_errors_name_no_key():
    client = speakers.HttpTranscriptClient("test-key", session=FakeSession([FakeResponse(404)]), sleep=lambda _: None)
    assert client.transcript(1) is None
    client = speakers.HttpTranscriptClient("test-key", session=FakeSession([FakeResponse(401)]), sleep=lambda _: None)
    with pytest.raises(speakers.SpeakerFetchError) as caught:
        client.transcript(2)
    assert "HTTP 401" in str(caught.value) and "test-key" not in str(caught.value)


def test_read_key_from_env_then_file(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text('OTHER=1\nCORTICO_API_KEY="from-file"\n')
    monkeypatch.delenv("CORTICO_API_KEY", raising=False)
    assert speakers.read_key([tmp_path / "absent", env]) == "from-file"
    monkeypatch.setenv("CORTICO_API_KEY", "from-env")
    assert speakers.read_key([env]) == "from-env"
    monkeypatch.delenv("CORTICO_API_KEY")
    with pytest.raises(speakers.SpeakerFetchError):
        speakers.read_key([tmp_path / "absent"])


def test_failure_message_names_the_file_only_when_one_was_written(tmp_path):
    out = tmp_path / "project_1_speakers.json"
    error = speakers.SpeakerFetchError("highlight 7: HTTP 401")
    assert speakers.failure_message(error, out) == (
        "Error: highlight 7: HTTP 401. Nothing was saved yet; run again once this is fixed."
    )
    out.write_text("{}")
    message = speakers.failure_message(error, out)
    assert str(out) in message and "run again to continue" in message
