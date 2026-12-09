"""Static checks on the eval request files and their hidden tests."""
import re
from pathlib import Path

EVALS = Path(__file__).resolve().parent.parent / "evals"
REQUESTS = EVALS / "requests"
HIDDEN = EVALS / "hidden_tests"

EXPECTED_STEMS = {"01-pluck", "02-between-query", "03-search-limit", "04-read-only"}


def _request_stems() -> set[str]:
    return {p.stem for p in REQUESTS.glob("*.md")}


def _hidden_stems() -> set[str]:
    return {p.name for p in HIDDEN.iterdir() if p.is_dir()}


def _test_names(folder: Path) -> list[str]:
    names: list[str] = []
    for f in folder.glob("test_*.py"):
        names += re.findall(r"^def (test_\w+)\(", f.read_text(encoding="utf-8"), re.M)
    return names


def test_the_four_expected_requests_exist():
    assert _request_stems() == EXPECTED_STEMS


def test_every_request_has_a_hidden_tests_folder_and_vice_versa():
    assert _request_stems() == _hidden_stems()


def test_each_hidden_folder_has_four_to_eight_tests():
    for stem in _hidden_stems():
        names = _test_names(HIDDEN / stem)
        assert 4 <= len(names) <= 8, f"{stem} has {len(names)} tests"


def test_hidden_test_names_are_unique_across_folders():
    all_names = [n for stem in _hidden_stems() for n in _test_names(HIDDEN / stem)]
    assert len(all_names) == len(set(all_names))


def test_requests_have_a_title_and_acceptance_bullets_and_do_not_mention_tests():
    for f in REQUESTS.glob("*.md"):
        text = f.read_text(encoding="utf-8")
        assert text.startswith("# "), f.name
        assert len(re.findall(r"^- ", text, re.M)) >= 3, f.name
        assert "hidden" not in text.lower(), f.name
