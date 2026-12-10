"""Static checks on the eval request files and their hidden tests."""
import json
import re
import tomllib
from pathlib import Path

EVALS = Path(__file__).resolve().parent.parent / "evals"
REQUESTS = EVALS / "requests"
HIDDEN = EVALS / "hidden_tests"

EXPECTED_STEMS = {
    "01-pluck", "02-between-query", "03-search-limit", "04-read-only",
    "05-multi-feature", "11-ts-shipping", "12-ts-cart-merge",
}
TS_STEMS = {"11-ts-shipping", "12-ts-cart-merge"}
TS_SHOP = EVALS / "repos" / "ts-shop"
REFERENCE = EVALS / "reference"
_TS_TEST = re.compile(r"""^\s*(?:it|test)\(\s*(['"`])(.+?)\1""", re.M)


def _request_stems() -> set[str]:
    return {p.stem for p in REQUESTS.glob("*.md")}


def _hidden_stems() -> set[str]:
    return {p.name for p in HIDDEN.iterdir() if p.is_dir()}


def _test_names(folder: Path) -> list[str]:
    names: list[str] = []
    for f in sorted(folder.glob("test_*.py")):
        names += re.findall(r"^def (test_\w+)\(", f.read_text(encoding="utf-8"), re.M)
    for f in sorted(folder.glob("*.test.ts")):
        names += [m[1] for m in _TS_TEST.findall(f.read_text(encoding="utf-8"))]
    return names


def test_the_expected_requests_exist():
    assert _request_stems() == EXPECTED_STEMS


def test_every_request_has_a_hidden_tests_folder_and_vice_versa():
    assert _request_stems() == _hidden_stems()


def test_each_hidden_folder_has_four_to_eight_tests():
    for stem in _hidden_stems() - {"05-multi-feature"}:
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


def test_ts_shop_assets_present():
    pkg = json.loads((TS_SHOP / "package.json").read_text(encoding="utf-8"))
    dev = pkg["devDependencies"]
    for name in ("jest", "ts-jest", "typescript", "@types/jest"):
        assert name in dev, name
    assert pkg["scripts"]["test"] == "jest"
    jest_config = (TS_SHOP / "jest.config.js").read_text(encoding="utf-8")
    assert "ts-jest" in jest_config
    assert (TS_SHOP / "tsconfig.json").is_file()
    lock = json.loads((TS_SHOP / "package-lock.json").read_text(encoding="utf-8"))
    assert "node_modules/ts-jest" in lock["packages"]
    assert "node_modules/" in (TS_SHOP / ".gitignore").read_text(encoding="utf-8")
    assert not (TS_SHOP / "node_modules").exists()
    sources = list((TS_SHOP / "src").glob("*.ts"))
    lines = sum(len(f.read_text(encoding="utf-8").splitlines()) for f in sources)
    assert 150 <= lines <= 300, lines
    visible = [n for f in (TS_SHOP / "tests").glob("*.test.ts") for n in _TS_TEST.findall(f.read_text(encoding="utf-8"))]
    assert 6 <= len(visible) <= 10, len(visible)
    for stem in TS_STEMS:
        spec = tomllib.loads((REQUESTS / f"{stem}.toml").read_text(encoding="utf-8"))
        assert spec["repo"] == "workspace/ts-shop"
        assert spec["hidden_dest"] == "tests/hidden"
        assert 5 <= len(_test_names(HIDDEN / stem)) <= 8, stem
        patch = (REFERENCE / f"{stem}.patch").read_text(encoding="utf-8")
        assert patch.startswith("diff --git a/src/"), stem
        assert "tests/hidden" not in patch, stem


def test_multi_feature_assets():
    stem = "05-multi-feature"
    request = (REQUESTS / f"{stem}.md").read_text(encoding="utf-8")
    for feature in ("length_between", "count_where", "first"):
        assert feature in request, feature
    assert len(re.findall(r"^## Feature \d", request, re.M)) == 3
    files = sorted((HIDDEN / stem).glob("test_*.py"))
    assert len(files) == 3
    for f in files:
        names = re.findall(r"^def (test_\w+)\(", f.read_text(encoding="utf-8"), re.M)
        assert 4 <= len(names) <= 6, f"{f.name} has {len(names)} tests"
    patch = (REFERENCE / f"{stem}.patch").read_text(encoding="utf-8")
    for symbol in ("def length_between", "def count_where", "def first"):
        assert symbol in patch, symbol
