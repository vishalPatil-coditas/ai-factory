from factory.events import RunLog


def test_runlog_redacts_keys(tmp_path):
    log = RunLog(tmp_path / "events.jsonl")
    log.log("x", "note", text="key gsk_abc123")
    assert "gsk_" not in (tmp_path / "events.jsonl").read_text()


def test_runlog_roundtrip(tmp_path):
    log = RunLog(tmp_path / "sub" / "events.jsonl")
    log.log("planner", "llm_call", alias="planner", ok=True)
    log.log("coder", "note", text="hi")
    events = log.read()
    assert [e["agent"] for e in events] == ["planner", "coder"]
    assert events[0]["kind"] == "llm_call" and events[0]["ok"] is True
    assert "ts" in events[0]


def test_runlog_read_missing_file(tmp_path):
    assert RunLog(tmp_path / "none.jsonl").read() == []


def test_runlog_redacts_openrouter_keys(tmp_path):
    log = RunLog(tmp_path / "events.jsonl")
    log.log("x", "note", text="key sk-or-v1-abc123", nested={"k": ["sk-or-v1-zzz"]})
    text = (tmp_path / "events.jsonl").read_text()
    assert "sk-or-" not in text
    assert text.count("[redacted]") == 2


def test_runlog_read_skips_partial_last_line(tmp_path):
    path = tmp_path / "events.jsonl"
    log = RunLog(path)
    log.log("a", "one")
    with path.open("a", encoding="utf-8") as f:
        f.write('{"ts": 1, "agent": "b", "ki')  # writer is mid-line
    assert [e["kind"] for e in log.read()] == ["one"]


def test_runlog_read_still_raises_on_corrupt_middle_line(tmp_path):
    import pytest

    path = tmp_path / "events.jsonl"
    path.write_text('{"kind": "a"}\nnot json\n{"kind": "b"}\n', encoding="utf-8")
    with pytest.raises(ValueError):
        RunLog(path).read()


def test_current_feature_is_added_to_events_without_one(tmp_path):
    from factory.events import RunLog

    log = RunLog(tmp_path / "events.jsonl")
    log.log("llm", "llm_call")
    log.feature = "f2"
    log.log("coder", "coder_call")
    log.log("orchestrator", "verify", feature="f9")  # an explicit field wins
    log.feature = None
    log.log("llm", "llm_call")
    assert [e.get("feature") for e in log.read()] == [None, "f2", "f9", None]
