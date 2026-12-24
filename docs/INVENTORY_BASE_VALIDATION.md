# Inventory base (1.0 + 1.1): validation fixes, test results, release blockers

Date: 2026-12-24. Covers the three fixes made after the independent validation
of commit `1c59bf3`: giving roles, locks/approvals/database rules, and the test
tool. Nothing here has been released, and section 1.2 has not been started.

## Test results (full suite, PostgreSQL 17.2, Windows)

| ran | passed | failed, old | failed, new | skipped | exit code |
|---|---|---|---|---|---|
| 2203 | 2187 | 14 | 0 | 2 | 0 |

Exit code 0 means "nothing unexpected", not "everything passed".

- **14 old failures, not repaired** (causes and exact errors in
  `scripts/known_test_failures.json`): 9 `test_consolidate_legacy_assignments`,
  3 `test_security_hardening`, 2 `test_openapi` (accepted on Windows only).
- **2 skipped:** `geo ... test_discover_shows_the_city_in_the_viewers_language`,
  `uploads ... test_public_url_uses_verified_arvan_path`.
- **Clock test** (`orders ... test_todays_reservations_and_waitlist`) and
  **disk test** (`monitoring ... test_one_unreadable_number_does_not_cost_the_others`)
  passed in this run. The disk test fails where the disk is 85% full or more and
  is then reported as "disk", separately.
- Not run: the new tests on SQLite.

**Does the tool notice a new failure in an old, known test?** In a copy of the
project two new errors were put into tests that are on the known list:

| Injected into | Error | Result |
|---|---|---|
| `test_expired_rows_are_ignored` | `AssertionError: new bug before the cleaning up` | NEW: "Listed as known, but this is a different error" |
| websocket user lookup (`core/middleware/websocket_auth.py`), seen by a known test | `KeyError: 'new bug'` | NEW: same reason |

That run (access, monitoring, accounts: 452 tests) ended with 2 new failures and
exit code 1.

## Migrations: bizcore 0003, inventory 0003 and 0004

| Question | Answer |
|---|---|
| Depend on | bizcore 0002; inventory 0002 and tenants 0038; then inventory 0003. Committed migrations are unchanged. |
| Change to stored data | None. One new table (`stock_review`), one partial index, the rest are functions and triggers. |
| Forward with data written before them | Every row identical, totals correct, old rows protected as well |
| Back | Every other row identical, and the earlier rules return exactly. **`stock_review` is dropped with its rows.** |
| Forward again | Same rules; reviews recorded earlier are gone |

Tried on a throwaway test database only.

## Refunds and the chain of managers

An earlier version of this file said a manager could not get refunds themselves.
That was wrong: two managers working together could. Closed (not committed yet),
see `docs/ACCESS_GRANTS_AND_REFUNDS.md`.

## Not installed in a release for now

`INVENTORY_INSTALLED` (environment, default off; `SmartRestaurant/settings.py`)
decides whether `bizcore` and `inventory` are installed. Off: none of their
tables, migrations, admin pages or addresses (`/api/modules/`, `/api/approvals/`,
`/api/inventory/`). Tests and `docker-compose.dev.yml` switch it on;
`scripts/run_tests.py --without-inventory` tests what a release installs. CI is
set up to do both.

- A release from `fe9a99b` then runs ten migrations: wallet 0006, orders 0018 and
  0019, tenants 0038 and 0039, access 0022 to 0024, menu 0029, settlement 0003.
  The other seven (bizcore 0001-0003, inventory 0001-0004) run when it is switched on.
- `access 0022` stays: `access 0023` builds on it. So the stock permissions and the
  two stock roles exist, without anything they open. They show in the console's
  permission list. Do not leave them out of the catalogue the server sends: the
  role editor saves what it finds there as the whole role, so permissions missing
  from it would be taken from a role without anybody seeing it.
- Do not switch it off again on a server where it was on: the tables stay, and
  deleting a business, branch or person that they point to is then refused by the
  database.

## Release blockers

None of these is done. Do not release the inventory base before all three are.

1. **A limited database user.** The application connects as the database
   superuser, which can switch off the triggers and empty the tables. It needs a
   user that does not own the tables; migrations keep a separate one.
2. **A guard against a destructive rollback.** Migrating `inventory` or
   `bizcore` back to zero drops the tables with their data, and going back to
   inventory 0002 drops the reviews. Nothing prevents it. Needed: a guard that
   refuses when there is data, an off-server backup and a tested restore. Until
   then go back with the code only, never with migrations.
3. **A real run of GitHub Actions.** `.github/workflows/tests.yml` has never run
   on GitHub. It has only been checked as a file, and its command run on Windows.
