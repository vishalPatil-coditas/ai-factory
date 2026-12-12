import json
import subprocess
from pathlib import Path

import pytest

from factory.standards import StandardsHit, format_hits, scan
from tests.conftest import _git

REACT_PKG = json.dumps({"dependencies": {"react": "^19.0.0", "@acme/sunset-ui": "^1.0.0"}})


def _repo(tmp_path: Path, files: dict[str, str] | None = None) -> tuple[Path, str]:
    repo = tmp_path / "repo"
    repo.mkdir(parents=True)
    for rel, text in (files or {"README.md": "x\n"}).items():
        _put(repo, rel, text)
    _git(repo, "init")
    _git(repo, "config", "user.name", "factory")
    _git(repo, "config", "user.email", "factory@example.com")
    _git(repo, "config", "core.autocrlf", "false")
    _git(repo, "add", "-A")
    _git(repo, "commit", "--no-verify", "-m", "initial")
    sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True, check=True).stdout.strip()
    return repo, sha


def _put(repo: Path, rel: str, text: str) -> None:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def _scan(repo: Path, base: str, files: dict[str, str]) -> list[StandardsHit]:
    for rel, text in files.items():
        _put(repo, rel, text)
    return scan(repo, base)


# --- Potato -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("path", "line"),
    [
        ("src/auth.ts", 'import GoogleProvider from "next-auth/providers/google"'),
        ("src/auth.ts", 'import Credentials from "next-auth/providers/credentials";'),
        ("srv/app.js", 'const LocalStrategy = require("passport-local").Strategy'),
        ("srv/app.js", 'import { Strategy } from "passport-google-oauth20"'),
        ("src/fb.ts", 'import { getAuth } from "firebase/auth"'),
        ("src/a.tsx", 'import { Auth0Provider } from "@auth0/auth0-react"'),
        ("src/a.tsx", 'import { ClerkProvider } from "@clerk/nextjs"'),
        ("src/a.ts", 'import { createClient } from "@supabase/auth-helpers-nextjs"'),
        ("src/a.ts", 'import { signIn } from "aws-amplify/auth"'),
        ("web/settings.py", 'INSTALLED_APPS = ["allauth", "allauth.account"]'),
        ("web/views.py", "from allauth.account.views import LoginView"),
        ("package.json", '    "@clerk/nextjs": "^5.0.0",'),
        ("requirements.txt", "django-allauth==0.61.0"),
    ],
)
def test_foreign_auth_sdk_flagged(tmp_path, path, line):
    repo, base = _repo(tmp_path)
    hits = _scan(repo, base, {path: line + "\n"})
    assert [h.rule for h in hits] == ["potato-auth-sdk"]
    assert hits[0].path == path and hits[0].line == 1
    assert "Potato rules in the rules folder" in hits[0].message


@pytest.mark.parametrize(
    ("path", "line"),
    [
        ("src/a.py", "from authlib.integrations.requests_client import OAuth2Session"),
        ("src/a.ts", 'import { Strategy } from "passport-oauth2"'),
        ("src/a.ts", 'import NextAuth from "next-auth"'),
        ("src/a.ts", 'import Custom from "next-auth/providers/oauth"'),
        ("src/a.ts", 'import { jwtVerify } from "jose"'),
        ("src/a.ts", 'const note = "firebase/auth is not used here"'),
        ("src/a.md", 'import x from "@clerk/nextjs"'),  # not a source-like file
    ],
)
def test_allowed_auth_code_is_not_flagged(tmp_path, path, line):
    repo, base = _repo(tmp_path)
    hits = [h for h in _scan(repo, base, {path: line + "\n"}) if h.rule.startswith("potato")]
    assert hits == []


@pytest.mark.parametrize(
    ("path", "line"),
    [
        ("src/hash.ts", 'import bcrypt from "bcrypt"'),
        ("src/hash.js", 'const bcrypt = require("bcryptjs")'),
        ("src/hash.ts", 'import { hash } from "argon2"'),
        ("app/models.py", "import bcrypt"),
        ("app/models.py", "from passlib.hash import pbkdf2_sha256"),
        ("app/models.py", "from werkzeug.security import generate_password_hash"),
        ("app/models.py", "u.pw = generate_password_hash(pw)"),
        ("requirements.txt", "bcrypt==4.1.2"),
        ("pkg/User.java", "new BCryptPasswordEncoder().encode(pw);"),
    ],
)
def test_own_password_login_flagged(tmp_path, path, line):
    repo, base = _repo(tmp_path)
    hits = _scan(repo, base, {path: line + "\n"})
    assert [h.rule for h in hits] == ["potato-password-login"]
    assert "Potato" in hits[0].message


def test_plain_hashing_is_not_password_login(tmp_path):
    repo, base = _repo(tmp_path)
    assert _scan(repo, base, {"app/h.py": "import hashlib\nh = hashlib.sha256(b'x').hexdigest()\n"}) == []


def test_flask_login_only_flagged_with_password_hashing(tmp_path):
    repo, base = _repo(tmp_path)
    alone = _scan(repo, base, {"app/a.py": "from flask_login import LoginManager, login_required\n"})
    assert alone == []
    repo2, base2 = _repo(tmp_path / "two")
    both = _scan(repo2, base2, {
        "app/a.py": "from flask_login import LoginManager\n",
        "app/b.py": "from werkzeug.security import check_password_hash\n",
    })
    assert sorted(h.rule for h in both) == ["potato-auth-sdk", "potato-password-login"]
    assert [h.path for h in both if h.rule == "potato-auth-sdk"] == ["app/a.py"]


@pytest.mark.parametrize(
    "line",
    [
        'client_secret = "abcd1234efgh"',
        'const clientSecret = "s3cr3t-value"',
        '  "client_secret": "abcd1234",',
        "CLIENT_SECRET: 'abcd1234'",
    ],
)
def test_hard_coded_client_secret_flagged(tmp_path, line):
    repo, base = _repo(tmp_path)
    hits = _scan(repo, base, {"src/potato.ts": line + "\n"})
    assert [h.rule for h in hits] == ["potato-client-secret"]
    assert "environment" in hits[0].message


@pytest.mark.parametrize(
    "line",
    [
        "client_secret = os.environ['POTATO_CLIENT_SECRET']",
        "const clientSecret = process.env.POTATO_CLIENT_SECRET",
        '{"client_secret": client_secret, "code": code}',
        'client_secret = ""',
        'const clientSecret = process.env.X ?? "fallback-value"',
    ],
)
def test_client_secret_from_env_is_fine(tmp_path, line):
    repo, base = _repo(tmp_path)
    assert _scan(repo, base, {"src/potato.ts": line + "\n"}) == []


def test_client_secret_literal_in_test_files_is_fine(tmp_path):
    repo, base = _repo(tmp_path)
    assert _scan(repo, base, {"tests/test_potato.py": 'client_secret = "fake-secret-1"\n'}) == []


# --- scope: added lines, ignored paths ---------------------------------------------------


def test_only_added_lines_count(tmp_path):
    repo, base = _repo(tmp_path, {"src/a.ts": 'import { getAuth } from "firebase/auth"\n'})
    assert scan(repo, base) == []  # present before the base commit
    _put(repo, "src/a.ts", 'import { getAuth } from "firebase/auth"\nconst x = 1\n')
    assert scan(repo, base) == []  # context line, not an added one


def test_ignored_paths_and_files(tmp_path):
    repo, base = _repo(tmp_path)
    files = {
        "node_modules/x/index.js": 'require("firebase/auth")\n',
        "dist/bundle.js": 'require("firebase/auth")\n',
        "package-lock.json": '{"@clerk/nextjs": {}}\n',
        "notes.txt": 'import "firebase/auth"\n',
    }
    assert _scan(repo, base, files) == []


def test_tracked_modification_and_line_numbers(tmp_path):
    repo, base = _repo(tmp_path, {"src/a.ts": "const a = 1\nconst b = 2\n"})
    hits = _scan(repo, base, {"src/a.ts": 'const a = 1\nconst b = 2\nimport { getAuth } from "firebase/auth"\n'})
    assert [(h.path, h.line) for h in hits] == [("src/a.ts", 3)]


# --- Sunset ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "line",
    [
        'import Button from "@mui/material/Button"',
        'import { DatePicker } from "antd"',
        "import { Box } from '@chakra-ui/react'",
        'import { Modal } from "@mantine/core"',
        'import Alert from "react-bootstrap/Alert"',
        'import { Dialog } from "primereact/dialog"',
        'import { Button } from "@nextui-org/react"',
        'import { Button } from "@heroui/react"',
        'import { Dialog } from "@headlessui/react"',
        'import * as Dialog from "@radix-ui/react-dialog"',
        'import { Menu } from "semantic-ui-react"',
        'import { Button } from "@fluentui/react-components"',
        'import { FaBeer } from "react-icons/fa"',
        'import { faUser } from "@fortawesome/free-solid-svg-icons"',
        'import { Plus } from "lucide-react"',
        '    "antd": "^5.0.0",',
    ],
)
def test_foreign_ui_kit_flagged_in_react_repo(tmp_path, line):
    repo, base = _repo(tmp_path, {"package.json": REACT_PKG})
    if line.startswith(" "):  # a package.json dependency entry
        files = {"package.json": REACT_PKG + "\n" + line + "\n"}
    else:
        files = {"src/App.tsx": line + "\n"}
    hits = _scan(repo, base, files)
    assert [h.rule for h in hits] == ["sunset-foreign-ui"]
    assert "Sunset UI rules in the rules folder" in hits[0].message


def test_sunset_rules_off_outside_web_ui_repo(tmp_path):
    repo, base = _repo(tmp_path, {"package.json": json.dumps({"dependencies": {"express": "^4"}})})
    files = {
        "src/a.ts": 'import { Plus } from "lucide-react"\nconst c = { color: "#ff0000" }\n',
        "src/components/ui/button.tsx": "export const x = 1\n",
    }
    assert _scan(repo, base, files) == []


@pytest.mark.parametrize(
    "package",
    [{"dependencies": {"@acme/sunset-ui": "1"}}, {"devDependencies": {"@acme/sunset-ui": "1"}}],
)
def test_sunset_rules_on_when_sunset_listed_or_dev_dependency(tmp_path, package):
    repo, base = _repo(tmp_path, {"package.json": json.dumps(package)})
    hits = _scan(repo, base, {"src/a.ts": 'import { Plus } from "lucide-react"\n'})
    assert [h.rule for h in hits] == ["sunset-foreign-ui"]


def test_sunset_rules_off_for_a_react_repo_without_sunset(tmp_path):
    # run 20261211-222201: TaskFlow uses plain React; its pie chart may use colours and its own components
    repo, base = _repo(tmp_path, {"package.json": json.dumps({"dependencies": {"react": "19"}})})
    hits = _scan(repo, base, {"src/Chart.jsx": 'import { Plus } from "lucide-react"\nconst c = <p style="#f97316" />\n',
                              "src/components/ui/button.jsx": "export const x = 1\n"})
    assert hits == []


def test_sunset_imports_are_fine(tmp_path):
    repo, base = _repo(tmp_path, {"package.json": REACT_PKG})
    text = (
        'import "@acme/sunset-ui/styles.css"\n'
        'import { Button, Page } from "@acme/sunset-ui"\n'
        'import { useState } from "react"\n'
        "export const A = () => <Page><Button>Save</Button></Page>\n"
    )
    assert _scan(repo, base, {"src/A.tsx": text}) == []


def test_restyling_a_sunset_component_flagged(tmp_path):
    repo, base = _repo(tmp_path, {"package.json": REACT_PKG})
    text = (
        'import { Button, Card as Panel, Stack } from "@acme/sunset-ui"\n'
        "export const A = () => (\n"
        "  <Stack>\n"
        '    <Button className="mt-4">Save</Button>\n'
        "    <Panel\n"
        "      title={x}\n"
        "      style={{ margin: 4 }}\n"
        "    >\n"
        "      hi\n"
        "    </Panel>\n"
        '    <div className="ok"><Stack gap="2" /></div>\n'
        "  </Stack>\n"
        ")\n"
    )
    hits = _scan(repo, base, {"src/A.tsx": text})
    assert [(h.rule, h.line) for h in hits] == [("sunset-restyle", 4), ("sunset-restyle", 7)]


def test_class_name_on_own_element_or_nested_is_fine(tmp_path):
    repo, base = _repo(tmp_path, {"package.json": REACT_PKG})
    text = (
        'import { Button } from "@acme/sunset-ui"\n'
        'export const A = () => <div className="mt-4"><Button onClick={() => f({ className: "x" })}>'
        '<span className="i" /></Button></div>\n'
    )
    assert _scan(repo, base, {"src/A.tsx": text}) == []


def test_restyle_in_file_without_sunset_import_is_not_flagged(tmp_path):
    repo, base = _repo(tmp_path, {"package.json": REACT_PKG})
    text = 'const Button = (p) => <button {...p} />\nexport const A = () => <Button className="x" />\n'
    assert _scan(repo, base, {"src/A.tsx": text}) == []


@pytest.mark.parametrize(
    "line",
    [
        'const s = { color: "#ff0000" }',
        "<div style={{ background: '#fff' }} />",
        '<span color="#1a2b3c" />',
        'const s = { border: "1px solid rgb(0, 0, 0)" }',
        "const c = `rgba(1,2,3,0.5)`",
    ],
)
def test_raw_colours_flagged_in_jsx_files(tmp_path, line):
    repo, base = _repo(tmp_path, {"package.json": REACT_PKG})
    hits = _scan(repo, base, {"src/A.tsx": line + "\n"})
    assert [h.rule for h in hits] == ["sunset-raw-colour"]


@pytest.mark.parametrize(
    "line",
    [
        'const s = { color: "var(--sunset-status-success)" }',
        '<a href="#add">jump</a>',
        '<a href="#top">jump</a>',
        'const id = "#"',
        "// colour was #ff0000 before",
        'const issue = "see #1234"',
    ],
)
def test_non_colour_hash_strings_are_fine(tmp_path, line):
    repo, base = _repo(tmp_path, {"package.json": REACT_PKG})
    assert _scan(repo, base, {"src/A.tsx": line + "\n"}) == []


def test_raw_colours_in_test_files_are_fine(tmp_path):
    repo, base = _repo(tmp_path, {"package.json": REACT_PKG})
    assert _scan(repo, base, {"src/A.test.tsx": 'expect(el).toHaveStyle("color: #fff")\n'}) == []


@pytest.mark.parametrize(
    ("path", "line"),
    [
        ("src/theme.css", ":root { --sunset-primary: #000; }"),
        ("src/theme.css", "  --sn-radius: 4px;"),
        ("src/A.tsx", 'el.style.setProperty("--sunset-primary", "x")'),
        ("src/A.tsx", 'const s = { "--sn-gap": "4px" }'),
    ],
)
def test_overriding_sunset_variables_flagged(tmp_path, path, line):
    repo, base = _repo(tmp_path, {"package.json": REACT_PKG})
    rules = [h.rule for h in _scan(repo, base, {path: line + "\n"})]
    assert "sunset-token-override" in rules


def test_reading_sunset_variables_is_fine(tmp_path):
    repo, base = _repo(tmp_path, {"package.json": REACT_PKG})
    css = ".ok { color: var(--sunset-status-success); margin: var(--sn-gap); }\n"
    assert _scan(repo, base, {"src/ok.css": css}) == []


def test_new_file_under_components_ui_flagged(tmp_path):
    repo, base = _repo(tmp_path, {"package.json": REACT_PKG})
    hits = _scan(repo, base, {"src/components/ui/button.tsx": "export const Button = () => null\n"})
    assert [(h.rule, h.path, h.line) for h in hits] == [("sunset-components-ui", "src/components/ui/button.tsx", 1)]
    repo2, base2 = _repo(tmp_path / "two", {"package.json": REACT_PKG})
    assert _scan(repo2, base2, {"src/components/Header.tsx": "export const H = () => null\n"}) == []


def test_clean_react_change_has_no_hits(tmp_path):
    repo, base = _repo(tmp_path, {"package.json": REACT_PKG})
    text = 'import { Page } from "@acme/sunset-ui"\nexport const A = () => <Page>hi</Page>\n'
    assert _scan(repo, base, {"src/A.tsx": text}) == []


# --- format --------------------------------------------------------------------------------


def test_format_hits_lists_location_rule_and_message():
    hits = [StandardsHit("src/a.ts", 3, "potato-auth-sdk", "use Potato"), StandardsHit("b.py", 1, "x", "y")]
    assert format_hits(hits) == "src/a.ts:3 [potato-auth-sdk] use Potato\nb.py:1 [x] y"
    assert format_hits([]) == ""


# --- detecting the Sunset UI package ---------------------------------------------------------


def test_sunset_checks_off_without_the_package_in_package_json(tmp_path):
    repo, base = _repo(tmp_path, {"package.json": json.dumps({"dependencies": {"react": "19"}})})
    _put(repo, "src/A.tsx", 'import { Plus } from "lucide-react"\nconst c = { color: "#ff0000" }\n')
    _put(repo, "src/components/ui/button.tsx", "export const Button = () => null\n")
    assert scan(repo, base) == []


def test_potato_checks_run_without_the_sunset_package(tmp_path):
    repo, base = _repo(tmp_path)
    _put(repo, "src/a.ts", 'import { getAuth } from "firebase/auth"\n')
    assert [h.rule for h in scan(repo, base)] == ["potato-auth-sdk"]


@pytest.mark.parametrize(("deps", "found"), [
    ({"@acme/sunset-ui": "1"}, "@acme/sunset-ui"),
    ({"sunset-ui": "1"}, "sunset-ui"),  # no scope
    ({"@other-org/sunset-ui": "1"}, "@other-org/sunset-ui"),
    ({"sunset-uikit": "1"}, None),  # a different package
    ({"my-sunset-ui": "1"}, None),
    ({"@acme/sunset-ui-icons": "1"}, None),
])
def test_find_sunset_package_reads_the_name_from_package_json(tmp_path, deps, found):
    from factory.standards import find_sunset_package, is_web_ui_repo

    repo, _ = _repo(tmp_path, {"package.json": json.dumps({"dependencies": deps})})
    assert find_sunset_package(repo) == found
    assert is_web_ui_repo(repo) == (found is not None)


def test_find_sunset_package_looks_in_nested_package_json_but_not_node_modules(tmp_path):
    from factory.standards import find_sunset_package

    repo, _ = _repo(tmp_path, {"client/package.json": '{"dependencies": {"@acme/sunset-ui": "1"}}',
                               "node_modules/x/package.json": '{"dependencies": {"sunset-ui": "1"}}'})
    assert find_sunset_package(repo) == "@acme/sunset-ui"


def test_sunset_imports_use_the_detected_name(tmp_path):
    repo, base = _repo(tmp_path, {"package.json": json.dumps({"dependencies": {"sunset-ui": "1"}})})
    text = (
        'import { Button } from "sunset-ui"\n'
        'export const A = () => <Button className="x">Save</Button>\n'
    )
    assert [h.rule for h in _scan(repo, base, {"src/A.tsx": text})] == ["sunset-restyle"]
