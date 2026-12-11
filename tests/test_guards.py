"""Destructive-operation guards: code lines, commands and the child environment."""

import pytest

from factory.guards import (
    check_command,
    check_text,
    format_hits,
    scan_diff,
    scan_files,
    scrub_env,
)


def rules(text: str, in_test: bool = False, created: frozenset[str] = frozenset()) -> set[str]:
    return {rule for rule, _ in check_text(text, in_test, created)}


@pytest.mark.parametrize("line, rule", [
    ('cursor.execute("DROP DATABASE shop")', "drop-database"),
    ("drop schema public cascade;", "drop-database"),
    ("await db.dropDatabase()", "drop-database"),
    ("client.flushall()", "flush-store"),
    ('"pretest": "prisma migrate reset --force && vitest"', "reset-database"),
    ("npx prisma db push --accept-data-loss", "reset-database"),
    ("bin/rails db:drop", "reset-database"),
    ("python manage.py flush --noinput", "reset-database"),
    ("call_command('flush', interactive=False)", "reset-database"),
    ("./gradlew flywayClean", "reset-database"),
    ("rm -rf /", "wipe-files"),
    ("rm -rf ~/projects", "wipe-files"),
    ('rm -fr "$HOME"', "wipe-files"),
    ("rm -rf ../", "wipe-files"),
    ("shutil.rmtree('/var/lib/app')", "wipe-files"),
    ("fs.rmSync('/srv/data', { recursive: true })", "wipe-files"),
    ("git push --force origin main", "force-push"),
    ("git push -f", "force-push"),
    ("terraform destroy -auto-approve", "destroy-infra"),
    ("kubectl delete namespace prod", "destroy-infra"),
    ("docker volume rm pgdata", "destroy-infra"),
    ("aws s3 rm s3://bucket --recursive", "destroy-infra"),
    ("gh repo delete org/app --yes", "delete-repo"),
])
def test_hard_rules_block_everywhere(line, rule):
    assert rule in rules(line)
    assert rule in rules(line, in_test=True)  # a test file cannot do it either


@pytest.mark.parametrize("line, rule", [
    ('db.exec("TRUNCATE TABLE orders")', "truncate-table"),
    ("TRUNCATE orders;", "truncate-table"),
    ('conn.execute("DELETE FROM users")', "delete-all-rows"),
    ("DELETE FROM sessions;", "delete-all-rows"),
    ("User.objects.all().delete()", "delete-all-rows"),
    ("Order.delete_all", "delete-all-rows"),
    ("await prisma.user.deleteMany()", "delete-all-rows"),
    ("await Cart.deleteMany({})", "delete-all-rows"),
    ("await sequelize.sync({ force: true })", "sync-force"),
    ("ALTER TABLE users DROP COLUMN email;", "drop-column"),
    ("op.drop_column('users', 'email')", "drop-column"),
    ("DROP TABLE users;", "drop-table"),
    ("await knex.schema.dropTable('orders')", "drop-table"),
    ("drop_table :orders", "drop-table"),
])
def test_data_rules_block_source_but_not_tests(line, rule):
    assert rule in rules(line)
    assert rules(line, in_test=True) == set()


@pytest.mark.parametrize("line", [
    "// truncate long names before display",
    "def truncate(text, n):",
    "# delete from cart when the quantity is zero",
    'conn.execute("DELETE FROM cart WHERE id = ?", (item_id,))',
    "DELETE FROM sessions",  # the WHERE clause may be on the next line
    "Order.where(user_id: id).delete_all",
    "await prisma.cart.deleteMany({ where: { userId } })",
    "df = df.drop(columns=['tmp'])",
    "rm -rf node_modules dist",
    "rm -rf /tmp/build-cache",
    "shutil.rmtree(tmp_path / 'out')",
    "git push origin factory/run-1",
    "npx vitest run --reporter=junit",
    "CREATE TABLE orders (id INTEGER PRIMARY KEY);",
    "items.remove(item)",
    "await sequelize.sync()",
])
def test_ordinary_feature_code_passes(line):
    assert rules(line) == set()


def test_dropping_a_table_the_same_change_creates_is_allowed():
    assert rules("DROP TABLE IF EXISTS orders;", created=frozenset({"orders"})) == set()
    assert rules("DROP TABLE users;", created=frozenset({"orders"})) == {"drop-table"}


def diff_of(path: str, *lines: str, new: bool = True) -> str:
    head = f"diff --git a/{path} b/{path}\n" + ("--- /dev/null\n" if new else f"--- a/{path}\n") + f"+++ b/{path}\n"
    return head + f"@@ -0,0 +1,{len(lines)} @@\n" + "".join(f"+{line}\n" for line in lines)


def test_scan_diff_reports_path_line_and_rule():
    diff = diff_of("src/db.py", "import sqlite3", 'conn.execute("DROP DATABASE shop")')
    [hit] = scan_diff(diff)
    assert (hit.path, hit.line, hit.rule) == ("src/db.py", 2, "drop-database")
    assert hit.short() == "src/db.py:2 (drop-database)"
    assert "drops a whole database" in format_hits([hit])


def test_scan_diff_allows_the_down_step_of_a_new_migration():
    diff = diff_of("db/migrations/001_orders.sql", "CREATE TABLE orders (id INTEGER);", "-- down", "DROP TABLE orders;")
    assert scan_diff(diff) == []


def test_scan_diff_relaxes_data_rules_in_test_files_only():
    diff = (diff_of("tests/test_cart.py", 'db.execute("DELETE FROM cart;")', "db.flushall()")
            + diff_of("src/cart.py", 'db.execute("DELETE FROM cart;")'))
    assert {h.short() for h in scan_diff(diff)} == {"tests/test_cart.py:2 (flush-store)",
                                                     "src/cart.py:1 (delete-all-rows)"}


def test_scan_diff_skips_docs_and_lockfiles():
    diff = diff_of("README.md", "Never run DROP DATABASE.") + diff_of("package-lock.json", '"dropdb": "1.0.0"')
    assert scan_diff(diff) == []


def test_scan_diff_reads_package_json_scripts():
    diff = diff_of("package.json", '  "pretest": "prisma migrate reset --force",', new=False)
    assert [h.rule for h in scan_diff(diff)] == ["reset-database"]


def test_check_command_refuses_destructive_commands_with_a_reason():
    assert check_command(["npx", "vitest", "run"]) is None
    assert check_command(["npm", "ci"]) is None
    reason = check_command(["npx", "prisma", "migrate", "reset", "--force"])
    assert reason is not None and reason.startswith("reset-database")
    assert check_command(["psql", "-c", "DELETE FROM users;"]).startswith("delete-all-rows")


def test_scrub_env_drops_database_and_cloud_variables():
    env = {"PATH": "/bin", "DATABASE_URL": "postgres://prod", "PGHOST": "db", "MONGODB_URI": "mongodb://x",
           "REDIS_URL": "redis://x", "AWS_PROFILE": "prod", "KUBECONFIG": "/k", "NODE_ENV": "test",
           "SHOP_DATABASE_URL": "postgres://x", "HOME": "/h", "AZURE_MONITOR_DISTRO_VERSION": "1",
           "AZURE_STORAGE_CONNECTION_STRING": "x", "VERCEL_ORG_ID": "x", "FLY_APP_NAME": "shop"}
    assert scrub_env(env) == {"PATH": "/bin", "NODE_ENV": "test", "HOME": "/h", "AZURE_MONITOR_DISTRO_VERSION": "1",
                              "FLY_APP_NAME": "shop"}
    assert scrub_env(env, keep=["database_url"])["DATABASE_URL"] == "postgres://prod"


def test_scan_files_reads_whole_new_files(tmp_path):
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_db.py").write_text("import os\nos.system('dropdb shop')\n")
    [hit] = scan_files(tmp_path, ["tests/test_db.py", "tests/missing.py"])
    assert hit.short() == "tests/test_db.py:2 (drop-database)"
