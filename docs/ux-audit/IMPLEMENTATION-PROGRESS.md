# UX-10 — журнал реализации

Разрешение владельца проекта получено в чате: «даю разрешение». Ветка feature/ux-implementation создана от 86bfa30971815e078484694c8cd0f554e37de4d9. Ветка проектирования сохранена. Разрешение на production не предоставлено.

## Пакеты

| Пакет | Статус |
|---|---|
| I00 | Clean CI accepted; external inventory open |
| I01 | Accepted for isolated implementation; workstation check deferred to I11 |
| I02 | Isolated E4 candidate verified; E3 retained-data clearance, coordinated activation and I02.3/I02.4 downgrade gates remain open |
| I03 | Started: target administration role boundary (isolated implementation) |
| I04–I09 | Implemented; remaining acceptance in I11 backlog |
| I10 | Complete in isolated target CI (875e9f3) |
| I11 | Software preparation complete; first-site acceptance pending |

## I00 — исходный baseline

- Проверены pyproject.toml, docker-compose.yml, alembic.ini, tests/conftest.py и .github/workflows/postgresql.yml. Python >=3.11, CI 3.12, PostgreSQL 16, legacy SQLite fixtures. Compose использует постоянный том; не запускать против неизвестной базы. Зависимости преимущественно с нижней границей.
- Коммит 16c4cd486e5dd1f4d000b6d0566a71be48e14bf1: существующий baseline workflow включён для push и PR реализации, workflow_dispatch, contents:read. Существующие проверки сохранены. Это не целевой J01–J10 и не доказательство успешного CI.
- DB1: фактические PostgreSQL revision/catalog/ACL/counts/conflicts/bootstrap parity не проверены. Изолированное окружение, версии зависимостей, результаты pytest и CI, migration head и восстановление пока не подтверждены. Не использовать реальные медицинские данные. Не выполнять destructive reset.
- Следующее: получить результат baseline CI, классифицировать failures/skips, проверить отдельное PG16 окружение и read-only DB1; затем I01 только после критериев I00. Не считать пакет Verified без доказательств.

Исходники приложения, миграции, тесты и утверждённые HTML не менялись. Изменение CI trigger и permissions — инженерное решение по UX-09.6C.

## I00.2 — исходный CI и инвентаризация

Runs 45823859419 and 45823882661 completed success. Job 139922888682 logs: PostgreSQL 16.16, Alembic 0011_login_throttles (head), pytest 488 passed, 36 warnings, 157.15s; no skips reported in summary. Chromium installation, core tables, shell syntax and existing encrypted backup/restore check succeeded. Restore check is limited to existing two-table assertion; not target DB7/DB8 acceptance. Existing SQLite tests and superuser connection remain baseline only.

Commit f1cbb166c52d0bf8c9beeec08ed4eb4b180b9b6b adds read-only catalog inventory and dependency versions to isolated CI: role flags, owners, ACL, constraints, triggers, estimated row counts, migration revision, pip check/freeze. Results pending. Estimated rows are not exact counts; conflict reconciliation, bootstrap parity, effective runtime ACL and reproducible dependency lock remain open. No external PG target inspected. I00 remains In progress; I01 not started. No application, migration, test or prototype changes.

## I00.3 — inventory and dependency baseline

Runs 45825482358 and 45825499654 success; job 139928474645 inventory succeeded. Python 3.12.16, PG16, revision 0011_login_throttles, pip check OK, 488 passed / 36 warnings (165.07s). Current CI role medarchive has superuser/createdb/createrole/login flags. All 36 pytest warnings are httpx per-request cookies deprecations (archive 3, packing 1, transfer 32); separate pytest-asyncio unset loop scope and Node punycode warnings. Do not suppress; address with fixture/auth work. Captured 44 exact package versions in constraints/ci-python312.txt from actual freeze, CI now consumes constraints and Python 3.12.16. Verification pending; no hash lock, runner/image/build tools not fully pinned. DB1 exact counts/conflicts/bootstrap parity and effective runtime ACL still open; no external database accessed. I00 remains in progress. No application or migration changes.

## I00.4 — constrained baseline verified

Runs 45849104189, 45849123641, 45849131538 success. Latest logs confirm constraints used, Python 3.12.16, pip check OK, revision 0011_login_throttles head, 488 passed / 36 warnings. Seven successful runs so far. Read actual DB1 gate 5H, bootstrap service/test, migrations/env.py and initial SQL. Initial SQL has 15 CREATE TABLE statements and no CREATE FUNCTION/TRIGGER statements; it is not equivalent to head. Application singleton bootstrap uses advisory transaction lock and row lock, existing idempotency test passed in baseline. Added read-only function/trigger definitions and exact table counts to disposable CI inventory; new run pending. No external database access, no data reset. DB1 bootstrap SQL/Alembic detailed reconciliation and retained-data conflict inventory remain open. I00 not closed; I01 not started.

## I00.5 — DB1 clean baseline reconciliation

Runs 45851708162 and 45851713974 success; job 140019485032: 488 passed, 36 warnings, 211.21s. Exact counts: 17 application tables empty, alembic_version one row. Function and trigger definitions captured in CI logs. Compared initial SQL with frozen SCHEMA_SQL in 0001: identical after trimming surrounding whitespace (13599 characters). README already prescribes Alembic. Historical SQL draft now explicitly marked non-installable in bcf7a60d03dcf83ae5e3183d4317e2bc780d55c9; SQL statements unchanged. Historical migration unchanged. Clean DB1 baseline evidence collected; external/retained data conflicts not verified, no production access. Effective target runtime ACL remains I01 evidence, not established by superuser baseline. I00 clean-environment work complete subject to verification of documentation-only change; do not mark external DB1 or release gate passed. I01 implementation may proceed in isolated environment only, with affected retained-data migrations blocked pending preflight. No application code, tests or migration changes.

## I01.1 — principal provisioning started

47cd1aaec4da72cda91103d25a56fb9debc5216b adds transactional bootstrap outside Alembic, four technical principals, fail-closed attributes/membership validation, controlled migrator SET ROLE, public schema CREATE revoke. CI executes twice and checks effective role membership and runtime DDL denial via session authorization. CI pending. No passwords, production execution, ownership transfer, runtime DML grants/revocation, backup read grants or migration URL integration yet. Existing application tests still use baseline privileged connection. I01 in progress; I00 clean baseline complete, external DB1 gate remains. No business roles or prototypes changed.

## I01.1 follow-up — CI syntax failure

Runs 45852528278, 45852548097, 45853347615 success. Runs 45853375450 and 45853381823 failed in new I01 assertion step after both bootstrap invocations succeeded: workflow contained single-dollar SQL delimiters, PostgreSQL syntax error. Fixed with named $i01$ delimiters in 5320c34147c4f40406576852ef58eb56f53d3dad; fetched workflow again and verified both pairs. New CI pending; ACL assertions not yet proven. No weakening of assertions, no production changes. I01.1 remains open.

## I01.1 — bootstrap assertions passed; independent login checks added

Runs 45854212593 and 45854228135 success. Latest job confirms I01 bootstrap step success, 488 passed / 36 warnings in 173.77s and existing backup restore success. Added independent TCP login tests in 9a3f5bae5eb1440a58e04ecc7e5b9086aa7047e9: disposable CI-only passwords, identity assertions, migrator SET ROLE positive, runtime/backup SET ROLE negative and runtime public DDL negative. Re-read workflow after commit. New CI pending. No deployment credentials or external DB access. Ownership, migration URL, backup read grants and final DML restrictions remain open; baseline application tests still privileged.


## I01.1 — dedicated Alembic integration CI (2026-11-26)

At HEAD 23f0b68e0b36a6460907c6d0f52a17374ec23a5e the dedicated migration URL was implemented but not exercised by the baseline workflow. Commit 7502cc0ea52b4d9ffc1958fd1ef9295aa5979a2b adds a separate isolated PostgreSQL 16 workflow, .github/workflows/i01-dedicated-migrator.yml. It bootstraps technical principals, provisions disposable CI credentials, grants owner schema creation rights in the clean test database, executes Alembic through the dedicated migrator, checks revision and public relation/routine ownership, checks runtime privilege boundaries, and rejects an incorrect dedicated migration identity. Existing baseline workflow is unchanged. Initial workflow run: https://github.com/destorrr/medarchive/actions/runs/45860768921 (in progress at journal update; outcome not yet established). These checks do not establish ownership transfer for an existing database, backup privileges, offline migration policy, or I01.1 completion. No production environment accessed.

## I01.1 — dedicated migration verified; backup implementation started

Runs 45860768921 and 45860795990 succeeded. Job 140051032938 logs confirm all 11 upgrades, head 0011_login_throttles, relation/routine owner assertions and rejection of wrong migration identity. Baseline runs 45860768407 and 45860795923 succeeded; job 140050979599 logs confirm 488 passed, 36 warnings, 212.48s, baseline backup/restore and expected privilege denials. Checklist 8/10 verified (clean database only). Existing-object ownership transfer and offline policy remain open.

Commits cea5c48ec4d16ee61e9e16c9cb30d1f12750c998, e7e36ad214f6b4d37c6a24d0d0ccfd074d7d13ab and e23a479a333572ae2e758a398de290c23b0d10f9 add separate backup URL with transitional fallback, owner-scoped public schema read grants and default privileges, and CI backup login/denial/encrypted restore checks. Results pending. Restore currently checks revision, not complete data or ACL reconstruction; backup completeness with nonempty synthetic data and future object privileges remains to be verified. No production changes. I01.1 remains open.

### I01.1 — backup restore CI correction
Foundation #1617–1620 succeeded; #1620 reported 488 passed, 36 warnings, 187.76s. Dedicated integration #5/#6 failed at pg_restore because the decrypted archive was outside the wrapper's mounted backup directory. Commit cb49b8ceb5b77849923401766cd6c9dd30a1bea0 moves the temporary restore archive into the mounted directory and adds synthetic row and sequence checks for future-object default grants and restore. New CI evidence pending. Checklist remains 8/10; ACL reconstruction and existing ownership transfer remain unverified.

### I01.1 — backup verified, final acceptance started
Foundation #1621/#1622 and dedicated integration #7/#8 succeeded. Job 140056944684: 488 passed, 36 warnings, 187.29s. Job 140056944752: backup identity, future table/sequence reads, four expected denials, encrypted dump, restore, synthetic rows and sequence assertions succeeded. Checklist 9/10 verified. Commit fefdf27b3193600d30cfe1c73693e1a0d05f7560 adds restore under owner, relation/index/routine ownership checks and reapplication of versioned backup grants with positive read and negative DELETE checks. CI pending. This is backup ACL reconstruction only, not complete runtime/API ACL reconstruction; existing database ownership transfer and offline/fallback policy remain open. No production changes.

### I01.1 — restore ownership verified; final transition rehearsal
Foundation #1623/#1624 and dedicated integration #9/#10 succeeded. Job 140059834911: 488 passed, 36 warnings, 161.38s. Job 140059833632: restored relation/index/routine ownership, reapplication of backup grants, positive read and denied DELETE succeeded. Commits 7049a6e20dfdd030063574cb313550be710b3c7d and dfebb83da19a24eb24e102cc7aa715f49fa4f898 reject offline SQL in dedicated mode (identity cannot be verified), retain transitional fallback and add CI rehearsal of ownership transfer from an isolated synthetic legacy role. REASSIGN OWNED is used only for that disposable role, not a production transfer recipe; actual retained database inventory remains external. Checklist 9/10 pending final CI. Full future runtime/API ACL reconstruction remains later work. No production changes.

### I01.1 — accepted in isolated CI (10/10)
Foundation #1625–1627 and dedicated integration #11–13 succeeded at final evidence SHA 936882a003f941c7b42e866671de420cb91f6a59. Job 140062208112: 488 passed, 36 warnings, 219.79s. Job 140062208225: all dedicated migration, backup/restore, offline rejection, legacy fallback and disposable legacy ownership transfer steps succeeded; logs confirm INSERT 0 1 and REASSIGN OWNED. I01.1 accepted for isolated implementation; production inventory and actual retained database transfer remain external gates. Full runtime/API ACL and DML retirement remain later packages. No production changes. I01.2 may start; I01 as a whole remains open.

### I01.2 — guarded PostgreSQL fixture
Foundation #1629: 494 passed, 36 warnings, 211.59s. #1631/#1632 failed at collection (ModuleNotFoundError: pg_fixture_guard); integration #16–18 succeeded but did not exercise the new fixture. Commits f16d3eaabedaec1b8180c242fad747bcf02a870a, 4767697e5f6e97f69df1eb3ff3acc92a7d9d493c, 68f49d3de15f3d820f629ce4c596e358ec92ee3a and 4c64a089b4a783b97e4186a9464c78976cff1c25 fix package import, add opt-in runtime fixture, real identity tests and dedicated CI database. Positive runtime and negative admin/migrator/backup/wrong database cases pending CI. Existing SQLite fixtures retained. No destructive cleanup or production access. Progress 2/8 verified; server identity not yet accepted.

### I01.2 — actual identity accepted; rollback fixture started
Foundation #1634–1637 and integration #20–23 succeeded. Job 140349116274: 495 passed, 5 dedicated-only skips, 36 warnings, 210.79s. Job 140349116332: 12 passed in 0.24s, including all five actual identity cases. Progress 3/8 (37.5%). Commits 671554f29acb42943d80afe3ea2d10e7953717ea, 684712d11c9a0fde1859b7d73a4532e94233abfe and 1ae3db0b96939ef83e00e9e6671880b9c5066bee add rollback-only fixture, synthetic probe tests and scoped CI grants plus final empty-table assertion. Pending CI; not a complete application-schema fixture or committed/concurrent fixture. No production changes, no destructive cleanup.

### I01.2 — rollback probe verified; migrated fixture database
Foundation #1638–1641 succeeded. Integration #25 failed with missing i01_fixture_probe (intermediate commit before CI provisioning); #26–27 succeeded. Job 140351238208: 14 passed in 0.27s. Rollback probe and final empty-state assertion verified. Commits aa28ba184db2baf8a41dc301efbcdc8e06ef9c48 and 9f9eb44abde7b4e846b83f273703016cf3f3a7cd migrate the disposable fixture database through dedicated migrator and add scoped runtime reads of cards, shipments, domain_events. Pending CI. Progress remains 3/8 until migrated fixture evidence; no broad runtime DML grants or production changes.

### I01.2 — migrated fixture accepted; independent sessions started
Foundation #1642–1644 and integration #28–30 succeeded. Job 140353832557: 495 passed, 8 dedicated-only skips, 36 warnings, 212.58s. Job 140353832730: 15 passed in 0.33s. Migrated fixture reads and rollback probe verified; progress 4/8 (50%). Commits bad5594b6ff37d29802ac74ef6fcc40d75df7c41 and ee4ef74e8c86c8b97c4fc58a2bbcb02d1c5f2f02 add independently guarded session pair and backend PID/uncommitted visibility/rollback assertions. Pending CI. This does not yet prove committed concurrency, lock contention or both winner orders. No production changes.

### I01.2 — independent sessions verified; committed contention pending
Foundation #1645–1647 and integration #31–33 succeeded. Job 140355885140: 495 passed, 9 dedicated-only skips, 36 warnings, 175.87s. Job 140355885287: 16 passed in 0.33s. Independent backend PIDs, uncommitted visibility and rollback verified. Commits 809825a487b1cc4e9f26582678ee223476d8d181 and 92a89285ece0d58f61c16d813c17def4e53e22ac add synthetic-probe-only DELETE grant and both session orders for bounded lock timeout (55P03), committed visibility, duplicate key (23505), targeted finally cleanup. Pending CI; progress 4/8. No application-table DELETE grants, no production changes. This is infrastructure contention, not business-command concurrency acceptance.

### I01.2 — concurrency accepted; synthetic application seed started
Foundation #1648–1650 and integration #34–36 succeeded. Job 140359117378: 495 passed, 11 dedicated-only skips, 36 warnings, 190.56s. Job 140359117590: 18 passed in 0.94s. Both session orders, bounded contention, committed visibility and probe cleanup verified. Progress 5/8 (62.5%). Commits ac93ba96407dc1589e213dc8b6077983e03e9cc4 and ef99e214cf33a97dc75d20bed27b26d81b9743c2 add deterministic synthetic branch, location, disabled employee and card, with runtime read-only relationship assertion. Pending CI. Seed is limited to current historical schema, not target business workflows; no real patient data or production changes.

### I01.2 — initial synthetic seed verified; reference entities expanded
Foundation #1651–1653 succeeded. Integration #37 failed on intermediate empty-card assertion; #38–39 succeeded. Job 140360961551: 495 passed, 12 dedicated-only skips, 36 warnings, 176.37s. Job 140360962252: 19 passed in 1.00s. Commits 8eb649ae58cbf4da097d8e2d0d2ccbd969fe5379 and d36cf23f8e0a93bfd8d42e134c9c3ceea1079aeb expand synthetic seed to all four disabled business-role identities, three location kinds, courier and box, and add runtime reference assertions. Pending CI; progress remains 5/8. Shipment and request seed not yet implemented. No production changes.

### I01.2 — reference seed verified; manifest and request seed added
Foundation #1654–1656 and integration #40–42 succeeded. Job 140365664638: 495 passed, 13 dedicated-only skips, 36 warnings, 190.25s. Job 140365664399: 20 passed in 0.86s. Commits b38b2cb20af85325a907b11e9fb7b58f65a28e61 and 83042de4ae906691e1a665a14dfb53055e08cbd6 add synthetic box cycle/membership, draft branch-to-archive manifest and separate archive card with historical single-card CO request. Runtime read assertions pending CI. Historical request shape is not target P-09 acceptance. Progress remains 5/8 until evidence. No production changes.

### I01.2 — synthetic seed accepted; final-state verification
Foundation #1657–1659 succeeded. Integration #43 failed on intermediate empty-shipment assertion; #44–45 succeeded. Job 140368475789: 495 passed, 14 dedicated-only skips, 36 warnings, 210.97s. Job 140368475663: 21 passed in 0.90s. Synthetic manifest and historical request verified; progress 6/8 (75%). Added always-run CI final-state check for empty probe, preserved baseline and no residual runtime connections, bounded statement timeout. No destructive database cleanup: disposable CI service lifecycle removes environment. Pending CI; local committed fixture cleanup and mandatory test manifest acceptance remain open.

### I01.2 — final-state CI and mandatory manifest verified
Foundation #1660–1663 and integration #46–49 succeeded. Job 140377976030: 495 passed, 14 dedicated-only skips, 36 warnings, 210.34s. Job 140377976151: 21 passed in 1.18s; mandatory manifest verified 21 passing cases. Final-state checks passed, including seeded table counts. Commits 59b6d31009b47e86b7b7fdaddc7cbdacc02d1138 and 7adc66392a82e043aad7bec5bc4c7fbf75b21082 recorded. Added eight report checker regression cases and strict xfail policy, pending CI. Local committed fixture lifecycle remains unverified; CI disposable cleanup accepted, progress 7/8 for CI scope only. No production changes.

### I01.2 — CI acceptance evidence and remaining seed gaps
Foundation #1664–1666 and integration #50–52 succeeded. Job 140384003295: 503 passed, 14 dedicated-only skips, 36 warnings, 212.64s. Job 140384003340: 8 checker tests passed, 21 mandatory tests passed, manifest and final state verified. CI checklist complete for prior scope; overall I01.2 remains open. Commits 9232c972f95cb7b3c323b11c06e0e7817030ffdb and 61fff2901c5e0980b54815da8fedee136ec927c2 add second branch, active synthetic principal with invalid login hash, third card, active/inactive shelves and runtime relationship checks. Pending CI. These are seed checks, not authorization acceptance. Local committed fixture lifecycle and target grouped request tests remain open/deferred respectively. No production changes.

### I01.2 — expanded seed and bounded cleanup regression evidence
Foundation #1667–1669 and integration #53–55 succeeded: expanded two-branch seed and shelf checks accepted. Commits 6e523e460e6f12d4a3a3d15a968383b3fd4f82b5, 71133e419dab1891359471e19a2b9f06359388f4 and 199f5b4f2b0220af14e00799295ee1d0437ad2ac restore fixture environment, bound runtime connection/command time and centralize scoped probe cleanup. Foundation #1670–1672 and integration #56–58 succeeded. Job 140390293331: 503 passed, 14 dedicated-only skips, 36 warnings, 208.92s. Job 140390293129: 8 checker tests passed, 21 mandatory cases passed, manifest and final state verified. Both concurrency orders exercised cleanup. Negative cleanup guard and environment restoration tests remain pending; actual local workstation execution not verified. Grouped request fixtures deferred to I02 schema. I01.2 remains open. No production changes.


### I01.2 — negative fixture regression acceptance (2026-11-27)

Verified GitHub Actions run 45965445578 (Foundation #1677, job 140392901984) and run 45965445609 (dedicated integration #63, job 140392902814): both completed successfully, including application tests, guarded runtime fixtures and disposable fixture final-state checks. Reported test totals: Foundation 505 passed, 18 skipped, 36 warnings; integration infrastructure 10 passed; mandatory PostgreSQL integration 25 passed; mandatory manifest verified. The 18 Foundation skips correspond to tests run in dedicated integration; these are not proof of local workstation execution.

Integration #60 failed at an intermediate mandatory-manifest mismatch after four new tests were added; subsequent #61–63 passed following manifest correction. I01.2 CI acceptance: PASS. Overall I01.2 remains open pending reproducible local PostgreSQL 16 setup and documentation acceptance. Deferred: grouped P-09 request fixtures (I02); role-scoped authorization checks (later packages); SQLite removal (I10); external I00 inventory; physical local workstation verification. The 36 Foundation warnings have not been separately classified for this final run. No production data or approved HTML prototypes changed.

### I01.2 — shared disposable local/CI runner

Commits b1b76f6abf4132c1950f41bd3437fb39596ebe0d and 4a115711865bb8c37f02a49fcec66501e2990b83 introduce scripts/run-i01-local.sh and replace the duplicated I01.2 workflow block with that runner. I01.1 workflow steps remain unchanged. Local prerequisites: Bash, local Unix-socket Docker engine, psql, Python 3.12 environment with dependencies installed using constraints/ci-python312.txt and editable dev extras. From repository root run `bash scripts/run-i01-local.sh`. The runner uses a new disposable postgres:16 container with loopback dynamic port, fixed synthetic-only credentials, no external database URL, guarded runtime fixtures, mandatory manifest and final-state assertions; it prints the temporary JUnit report directory. No production database or patient data is required. Native Windows support is not established. The new runner has not yet been executed or accepted; CI and actual workstation evidence remain pending. Do not mark I01.2 closed based on this documentation commit.


### I01.2 — shared runner CI acceptance (2026-11-27)

Verified push runs via GitHub Actions REST API at d550e4d04fa815edfbebf60ce5203d162650d1e7: Foundation #1681 (45970673804, job 140410054528) and Integration #67 (45970674242, job 140410056118), both success; all listed steps succeeded, including the shared guarded runtime runner. Integration #66 (45970646362) at 4a115711 also succeeded. Shared runner CI acceptance: PASS. Actual developer workstation execution remains unverified; native Windows support not established. Detailed test counts for these latest runs not extracted; previous counts remain historical evidence. I02 preparation may proceed in the isolated branch; overall I01.2 local acceptance remains open. No production changes.


### I01 — implementation gate accepted; workstation check deferred (2026-11-27)

Owner approved deferral of actual local workstation execution to I11. I01.1 and I01.2 accepted for isolated implementation based on recorded successful CI, including shared runner #67 and Foundation #1681. I01 implementation gate closed; I02 may proceed. I11 must verify the documented runner on the actual workstation and record evidence before final acceptance. External retained database inventory, final runtime/API ACL and DML retirement remain separate gates; no production readiness claim. No production changes.


### I02 — owner-confirmed custody rule (2026-11-27)

Owner explicitly confirmed that actual handover transfers responsibility to the courier on every supported route: branch to archive, archive to central office, central office to archive. Assignment/draft alone does not transfer responsibility. Receipt transfers responsibility to destination for the received objects (ordinary box and contents, P09 individual card); unreceived objects remain courier responsibility. This clarification supersedes conflicting earlier interpretations that archive retains responsibility during P09 transit. Courier remains a directory entity, not an application role. Reconcile affected design contracts before implementing custody guards. No schema changes in this commit.

### I02.1 — additive request item storage accepted (2026-11-27)

Revision 0012_archive_request_items, commit 653cee9e546a2445587877fca37ad546dad4a6a7, introduces transitional item storage. Seven constraint tests are wired into the guarded synthetic runner; upgrade from 0011 with retained synthetic legacy rows, empty downgrade and rejection of populated downgrade are rehearsed. Foundation run 46000514018 and dedicated integration run 46000514064 at 2d85262867d714065e17e2b7e931ee78ec80618a completed successfully. Acceptance is limited to additive storage; no grouped application writer, cross-model reservation enforcement, reason catalog, reconciliation or production cutover is approved. I02 remains open. Next: additive shipment links and receipt storage.


### I02.2 — additive shipment links and receipt storage accepted (2026-11-27)

Revision 0013_shipment_receipt_links (9f822bae19839528ba520e0e5712073df8b02511) adds nullable unique fulfillment links and paired receipt metadata to card and box manifest rows. Verified Foundation #1704 (46025982827) and dedicated integration #90 (46025982682) at d3f9dcfe6016f781fe2267e4db726d3bcec4952a: both success. Integration logs report 10 infrastructure, 25 mandatory I01 and 16 I02 cases passed (51 total); I01 manifest verified. Nine I02.2 cases cover nullable legacy links, receipt pairs, foreign keys, catalog uniqueness and actual duplicate inserts. Rehearsals verify empty downgrade/re-upgrade with retained legacy rows and refusal of downgrade with populated request link or card/box receipt metadata. Independent populated request_item_id downgrade case remains untested. Intermediate failures were corrected by test-only fixture grants; no production ACL change. Acceptance is limited to additive storage, not route-aware receipt commands, grouped request writers, reconciliation, custody or final guards. I02 remains open. Strict I02 JUnit manifest and dynamic head checks remain follow-up infrastructure work.


### I02.3 — additive writeoff request storage; acceptance pending (2026-11-27)

Revision 0014_card_writeoff_requests (eb3a49c703cf8a2840908d55284209f6e59fda52) adds transitional storage; 2dbcb8a3e79ac9fbfbad83b8cbb96e0806fc4477 adds 11 constraint cases. Integration #101 (46033721509, ec64db26762039b15e9ef0b7ef635629dfc7396f) failed at guarded runtime fixture verification with Mandatory manifest mismatch: manifest required the new cases before runner inclusion. Corrected by 3ef3f3b8acf7ba1dbf846f50e58857068627fdc9; Integration #102 and #103 succeeded. Verified Actions metadata for #103 (46034467144) and Foundation #1717 (46034467160), both success at 23e304cdad68cc1022dbf42f2ecf9121654d1e8f. Prior recorded integration evidence: 19 infrastructure, 25 I01 and 27 I02 cases passed, 71 total. Owner terminology: writeoff request is distinct from P09 archive request. Migration source contains a populated-table downgrade guard, but its independent execution and preservation of the saved row/revision remain unverified. I02.3 remains open. No workflow cutover, production access or business-rule changes. Local execution unavailable in current environment (no PostgreSQL server or Docker). Overall isolated package acceptance: 2/12.


### I02.4 — discrepancy storage checkpoint

Revision 0015 added in d313da8; Integration #105 failed on unconditional downgrade rejection. Fix 1e2ee6a exposed malformed SQL dollar quoting in Integration #106. Corrected in 7b5b4e6; Integration #107 and Foundation #1721 passed. Eight discrepancy storage tests added in d2a4a39; Integration #108 and Foundation #1722 passed, but the new tests are not yet confirmed in the mandatory PostgreSQL suite. I02.4 remains open. Populated downgrade rehearsal remains outstanding. No production changes.

### I02.4 — mandatory integration evidence (2026-11-28)

Integration #110 (46043326668) failed at intermediate commit 551f3d578ab914b94814f77d6f891cc41cb1fa5c: 27 I02 cases passed, eight discrepancy cases missing from runner. Corrected in 709ae7f8d14d2244a4f4189b3f6fc129dccba563. Verified exact-SHA Integration #111 (46043335697, job 140656310610): 19 infrastructure, 25 mandatory I01 and 35 mandatory I02 cases passed (79 total); both mandatory manifests verified, all steps successful. Foundation #1725 (46043335932, job 140656310736): 514 passed, 53 skipped, 36 warnings; all steps successful. Discrepancy storage tests now verified in dedicated CI. Populated downgrade rehearsals for 0014 and 0015 remain outstanding; neither package is fully accepted. Overall isolated package acceptance remains 2/12. No production changes.

### I02 — open acceptance gates and support escalation (2026-11-28)

Owner approved continuing independent implementation work while OpenAI support investigates the blocked tool operation. GitHub HTTP 400 on tree retrieval resolved by resolving commit and tree SHA first; both migration sources 0014 and 0015 read successfully. The proposed populated downgrade regression update to scripts/run-i01-local.sh was blocked before commit by the tool safety system. No new runner change or CI evidence resulted. Do not bypass the block or relax the migration guards. Support confirmed escalation to a human specialist; response pending, no case number supplied. I02.3 and I02.4 remain open pending independent populated downgrade evidence. Proceed with I02.5 additive receipt-correction storage only after reviewing approved contracts. I02 overall acceptance remains blocked by outstanding gates; isolated package acceptance 2/12. No production changes.

### I02.5 — receipt correction contract and mapping (2026-11-28)

Existing DomainEvent correction_of_event_id self-reference (RESTRICT) and append-only trigger confirmed in revisions 0001/0002; legacy shipment.received is whole-shipment evidence, not a per-box receipt. Storage proposal be25c38; structural regression e743f95; pure typed payload and tests d76ca7c/1319ffa; original receipt identity validator and tests 4b1d346/ef551f6. Exact-SHA CI at ef551f67fd14f419a582c0b5a7801e36b733a061: Foundation #1735 (46102118945, job 140846663266), 544 passed, 53 skipped, 36 warnings; Integration #121 (46102118895, job 140846663079), 19 infrastructure, 25 I01, 35 I02 passed; mandatory manifests verified. New adapter 3d11b2e and 11 test cases 203e050 construct a transient DomainEvent with original reference and independent actor, without persistence or state changes. CI for these latest changes pending. Test-only catalogs/types are not approved product vocabulary. Actual reason catalog, event type/version, authorization, manifest validation, compensation and protected command remain open. No additional migration selected; no claim of complete E2 acceptance. I02.3/I02.4 populated downgrade evidence still outstanding; overall accepted packages 2/12. No production changes.

### CI verification rule — owner instruction (2026-11-28)

For each implementation step, enumerate every workflow run for every commit created during that step, including intermediate source/test/documentation commits. Verify exact SHA, conclusion, job logs and test counts/mandatory manifests where applicable. Record failures and subsequent fixes explicitly; never infer success from the final two runs alone. Do not advance to the next implementation step until the current step's runs are accounted for and required checks are successful. Pending runs are not acceptance evidence.

### I02.5 — adapter CI verified; Foundation persistence test added

All six runs from the previous step completed successfully: 3d11b2e Foundation #1736 (46102537433, 544 passed), Integration #122 (46102537446); 203e050 Foundation #1737 (46102545990, 555 passed), Integration #123 (46102546624); 8a1e7d9 Foundation #1738 (46102560641, 555 passed), Integration #124 (46102560636). All Foundation runs had 53 skipped and 36 warnings; each dedicated run had 19 infrastructure, 25 I01 and 35 I02 passing cases, both manifests verified. Added a rollback-only synthetic PostgreSQL Foundation storage test in 8a8be15dd15ef90f993a31549f062e9bf65668d0, using existing fixture permissions; validates independent event ID, original event reference, reason, original metadata and two stored events. This is generic storage evidence only, not proof of actual manifest membership, route, permissions, approved reason codes or business-command execution. CI pending. No change to migrations, production data or runtime ACL. I02.3/I02.4 rollback evidence remains outstanding. Overall acceptance 2/12.

### I02.5 — Foundation storage verified; integrity regression checkpoint

All four runs from the previous step verified by exact SHA and job logs: 8a8be15 Foundation #1739 (46102989202, job 140849416095), Integration #125 (46102989235, job 140849416298); 542cf65 Foundation #1740 (46103000253, job 140849448665), Integration #126 (46103000359, job 140849449318). Both Foundation runs: 556 passed, 53 skipped, 36 warnings. Both dedicated runs: 19 infrastructure, 25 I01, 35 I02 passing; mandatory manifests verified. All job steps successful. Synthetic correction storage test passed. Added three Foundation regression cases for missing original FK and append-only protection of original/correction events in 6ad5c8650524b017c9c9717039f22bb4983d1b05. Latest CI pending; verify every run for both this step's commits. Existing schema reused, no DDL or ACL changes. Storage evidence does not establish actual box manifest membership, finalized product reason/event vocabulary or protected I05 command behavior; these gates remain open. I02.3/I02.4 populated downgrade rehearsals remain outstanding. Overall accepted packages 2/12.

### I02.5 — generic storage verified; final contract gate remains open

All four runs for 6ad5c8650524b017c9c9717039f22bb4983d1b05 and 4417da99abc1a5c91a4226ff6526298d185c7797 verified by SHA and logs: Foundation #1741 (46103681322, job 140851559648), #1742 (46103694078, job 140851598414), both 559 passed, 53 skipped, 36 warnings; dedicated #127 (46103681330, job 140851559990), #128 (46103694081, job 140851598730), both 19 infrastructure +25 I01 +35 I02 passed and mandatory manifests verified. All job steps successful. Generic storage, self-FK and append-only integrity verified; no new DDL needed for that component. Detailed checkpoint 47317df54eed40d680fc4b41de921ff561be3666. E2 specification requires final affected-field contracts, so I02.5 is not formally accepted: receipt event vocabulary/version, reason catalog, actual manifest binding and command/compensation boundaries remain unresolved. Next resolve from existing approved specifications without inventing business rules. E3/E4 not accepted or started on this evidence. I02.3/I02.4 rollback rehearsals remain outstanding; 2/12 accepted overall. Verify every CI run for this step's documentation commits. No production changes.

### I02.5 — actual manifest binding resolver (2026-11-28)

All four CI runs from the preceding step verified by exact SHA, job logs and successful steps: 47317df Foundation #1743 (46104151952, job 140853016927), Integration #129 (46104151944, job 140853017050); 12cdcd4 Foundation #1744 (46104164951, job 140853059038), Integration #130 (46104164943, job 140853059167). Foundation each 559 passed, 53 skipped, 36 warnings; dedicated each 19 infrastructure, 25 I01, 35 I02 passed, both mandatory manifests verified. Added read-only actual shipment/box membership and incoming archive route resolver 6a4a9d0, four Foundation integration cases 2304fc5. No autoflush, write or commit in resolver; authorization and transactional locks/rechecks remain duties of future protected command. Tests use real manifest but synthetic receipt vocabulary. Production event names/version, reason catalog, compensation matrix, authorization and concurrency remain open. No new DDL/ACL, no production changes. Verify all runs for all three commits before advancing. Accepted packages 2/12.

### CI continuation rule — owner instruction (2026-11-28)

After verifying all CI runs of the current step, immediately proceed to the next eligible implementation step without asking for routine confirmation. If a run fails, inspect its exact logs, correct the underlying defect without weakening safeguards, launch CI again and verify every intermediate and corrective commit until required checks succeed. Record failed runs and their resolution rather than hiding them. Pending CI, unavailable tools and unresolved business decisions are explicit gates, not reasons to report completion. This rule applies within available execution time and does not imply background execution.

### I02.5 — manifest resolver verified; fixed event vocabulary

All six preceding CI runs verified by SHA and job logs: 6a4a9d0 Foundation #1745 (46104645619, job 140854559686, 559 passed), Integration #131 (46104645610, job 140854559789); 2304fc5 Foundation #1746 (46104664088, job 140854614940, 563 passed), Integration #132 (46104664086, job 140854614851); 2b19abe Foundation #1747 (46104675905, job 140854652154, 563 passed), Integration #133 (46104675898, job 140854652095). All Foundation runs 53 skipped, 36 warnings; all dedicated runs 19 infrastructure +25 I01 +35 I02, both manifests verified. All job steps successful. Four real-manifest/synthetic-event cases passed. Engineering choice for new per-box event names: shipment.box_received and shipment.box_receipt_corrected, payload version 1, distinct from legacy shipment.received. Implemented constants 88d834a, server-bound read-only resolver c1d5606, one unit test 2dbd84d. No production producer switched; reason catalog remains server-supplied, permission/compensation/transaction contract and final event envelope remain open. Verify all CI for these commits and this journal commit. I02.5 not accepted, 2/12 accepted overall. No DDL/ACL/production changes.

### I02.5 — fixed event vocabulary CI verified; incoming route regression

All eight preceding runs verified by exact SHA and logs: 88d834a Foundation #1748 (46105063751, 563 passed), Integration #134 (46105063757); c1d5606 Foundation #1749 (46105069368, 563 passed), Integration #135 (46105069370); 2dbd84d Foundation #1750 (46105074992, 564 passed), Integration #136 (46105075029); 1f2f7bb Foundation #1751 (46105089501, 564 passed), Integration #137 (46105089488). All Foundation runs 53 skipped, 36 warnings; dedicated runs each 19 infrastructure, 25 I01, 35 I02, both manifests verified; all steps successful. Added four Foundation cases ef9f438 exercising fixed vocabulary on branch and CO to archive routes, including legacy whole-shipment event rejection and no implicit write. Original receipt remains synthetic. Production reason catalog and compensation/permission contracts not specified by inspected sources; no fabricated business decisions. No producer cutover or DDL/ACL changes. Verify all runs for both this step's commits. I02.5 remains open, 2/12 packages accepted.


### I02.5 — individual box receipt metadata binding

Previous four runs reported verified in handoff: Foundation #1752/#1753 (568 passed, 53 skipped, 36 warnings each), Integration #138/#139 (19 infrastructure, 25 I01, 35 I02 each; both manifests). Map existing 0013 receipt columns and pair constraint on ShipmentBox; read stored pair directly in resolver and reject absent metadata or mismatched original actor. Timestamp equality deferred until individual receipt producer contract is established; pre-compensation validation only, not historical replay. Existing route fixtures now populate actual receipt metadata in isolated tests; add missing and mismatched actor cases and structural mapping test. No new DDL, producer cutover, ACL or compensation rules. CI pending; I02.5 not accepted. Overall 2/12.


### I02.5 — E2 manifest guard conflict discovered

Exact SHA 05db3c38bfefb9a2aca2ceb499280927d155de57: Foundation #1754 (46106617860, job 140860715533) failed application tests: 8 failed, 563 passed, 53 skipped, 36 warnings; backup/restore step skipped. Dedicated #140 (46106617894, job 140860715716) successful, all steps; 19 infrastructure +25 I01 +35 I02, both manifests verified. All eight failures were fixture writes to shipment_boxes after handover, rejected by medarchive_guard_manifest_mutation (23514). UX-09-05E explicitly places replacement of receipt/manifest guards in coupled E4. Preserve the guard, no fabricated pre-handover receipt or trigger bypass. Extract and test pure metadata validator (valid, absent time/actor, wrong actor); E2 integration checks actual manifest rejection paths, both routes, legacy vocabulary rejection and explicit post-handover write denial with unchanged metadata. Positive database resolver with real post-handover receipt and mismatched persisted actor remain mandatory E4 integration gates, not passing E2 evidence; I02.5 remains open. No DDL/ACL or production producer changes. Verify all CI for corrective commit. Overall 2/12.


### I02.5 — corrective CI verified; storage contract hardening

Exact SHA 9ae29cf13b3ef50acb52834572af36e740078fc2: Foundation #1755 (46107109205, job 140862206529), 574 passed, 53 skipped, 36 warnings; Integration #141 (46107109154, job 140862206499), 19 infrastructure +25 I01 +35 I02, both manifests verified; all jobs/steps successful including Foundation backup/restore. All runs of failed and corrective commits accounted for. Proceeded directly to next eligible step: explicit rejection of non-object original JSONB payloads and five unit regressions; updated I02-05 storage contract with E2/E4/I05 boundaries, authoritative relational reference, versioned payload and remaining compensation/envelope gates. No DDL/ACL/production changes. I02.5 remains open; 2/12 overall. Verify every CI of this commit before dependent work. Owner reiterated mandatory immediate continuation after successful CI within the same response; do not stop for routine permission or merely announce next step when executable work remains.


### I02.5 — historical correction read integrity

Verified all CI at exact SHA 92f4d0ed32fe22540d9a424404b8b6fbcf485aea: Foundation #1756 (46107983250, job 140864919624) 579 passed, 53 skipped, 36 warnings; dedicated #142 (46107983198, job 140864919564) 19 infrastructure +25 I01 +35 I02, both manifests verified; all steps successful including backup/restore. Implemented stored-pair integrity reader, 24 unit cases for valid pair and malformed historical references/envelopes/payloads/originals. Historical reader does not depend on current reason catalog or receipt projection. No DDL, ACL, production or business outcome changes. CI pending for this commit; I02.5 not accepted; overall 2/12. After CI, prioritize remaining actual acceptance gates rather than expanding isolated helpers indefinitely.


### Independent shared frontend foundation — UX-09.6A

All CI at b1809540fa5a07af214af648a4c743a8a8afe6fb verified: Foundation #1757 (46108967445, job 140867998429) 603 passed, 53 skipped, 36 warnings; dedicated #143 (46108967477, job 140867998577) 19+25+35 passed, both manifests, all steps successful. I02 remains open; I02.3/4 downgrade tool blocker retained, I02.5 compensation storage sufficiency unresolved. UX-09-06A explicitly allows shared frontend shell/components after I01 and stable contracts. Started independent opt-in design tokens and Jinja panel/feedback primitives with five semantic/escaping tests and five real Chromium workspace token/overflow tests. No live template switch, no role/route/permission changes, no prototype modifications. Analytics workspace is a presentation variant, not a role. CI pending. No I03 or I09 business acceptance claimed. Overall 2/12 accepted.


### I02.5 — return to storage closure

Owner directed frontend pause and I02.5 completion first. All CI for 41e530e66939306373bd5a51f0b0e2be4be03371 verified by exact SHA and logs: Foundation #1758 (46110071582, job 140871423163), 613 passed, 53 skipped, 36 warnings; dedicated #144 (46110071727, job 140871423253), 19 infrastructure +25 I01 +35 I02, both manifests verified; all steps successful including backup/restore. Frontend changes retained, no new frontend work. Reviewed approved repeat receipt and separate correction effects (UX06 readiness 2026-11-21). Final historical storage boundary uses existing append-only DomainEvent, separate IDs for repeated receipts and references to individual original receipt. Added real PostgreSQL rollback-only roundtrip for two synthetic receipt/correction pairs, fresh ORM load and cross-pair rejection. No production mutation, no guard bypass, no new DDL or reason/permission/outcome values. I02.5 historical additive storage closure candidate pending CI; E4 effective receipt projection and I05 exact compensation/authorization remain separate required gates. I02.3/4 blocked downgrade tests unchanged. Overall 2/12; no package acceptance claimed before CI.


### I02.5 — historical additive storage accepted

Verified every CI run at a636e37bad30893de13cbff0c588eb8ef1860b47: Foundation #1759 (46110773318, job 140873582881), 614 passed, 53 skipped, 36 warnings; dedicated #145 (46110773356, job 140873582952), 19 infrastructure +25 I01 +35 I02, both manifests verified; all steps successful including encrypted backup/restore. PostgreSQL repeated receipt/correction roundtrip passed. I02.5 historical additive storage accepted without new revision. Local I02 tracked substeps 3/5 (60%); overall accepted packages 2/12. E2/E3/E4 overall not accepted; I02.3/4 populated downgrade blocker remains, effective receipt projection/compensation/permissions are mandatory later gates. Frontend pause respected through this acceptance. No new business rules, migrations or production changes. Next eligible independent work must not bypass blocked acceptance or dependency gates. Verify CI of this documentation commit.


### I02/E3.1 — initial read-only reconciliation implementation

Verified all CI at b8b4ac74a806c84ccf5ed0cc0b07986bc415541d: Foundation #1760 (46111259900, job 140875083776), 614 passed, 53 skipped, 36 warnings; dedicated #146 (46111259901, job 140875084097), 19+25+35 passed, both manifests, all steps successful. I02.5 historical storage accepted. Owner authorized E3 then E4. Added count-only PostgreSQL inventory adapter and three rollback-only Foundation tests for stable counts, viewer/courier duplicates, unmapped request/individual placement. See I02-E3-RECONCILIATION.md. No migration, writes to retained data, production access, frontend changes or guard bypass. CI pending. E3.1 partial, E3/E4 not accepted; I02.3/4 blocked. Overall 2/12.


### I02/E3.1 — inventory integration coverage expanded

All CI for 7a92ee0be9ac74616006427390415bfb76688c65 verified: Foundation #1761 (46112178861, job 140877933964) 617 passed, 53 skipped, 36 warnings; dedicated #147 (46112178835, job 140877933981) 19+25+35 passed, both manifests, all steps successful including backup/restore. Added five parametrized PostgreSQL cases for four legacy incoming/excluded route combinations and mismatched additive item link; corrected diagnostic courier whitespace normalization and exercised tabs/newlines. CI pending. No guard bypass, no retained data access or production changes. E3.1 partial; I02.3/4 blocker unchanged; no package acceptance claimed.


### I02/E3.1 — fixture regression fixed

Verified all runs at 70f04cd62a687d816f156be2c4f5c58de601e730. Foundation #1762 (46112620630, job 140879304848) failed application tests: 1 failed, 621 passed, 53 skipped, 36 warnings; backup/restore skipped. Dedicated #148 (46112620608, job 140879304630) all 18 steps successful, 19+25+35 cases, both manifests verified. Root cause: Python fixture supplied literal escaped strings rather than actual whitespace. Corrected test data, without weakening assertion or changing SQL. New CI pending; E3.1 not yet accepted. No changes to migrations, runtime guards or production data.


### I02/E3.1 — remaining inventory coverage

Verified all CI at ae9ef3993b119a8d44bb3ef882f6d010dac0a6c5: Foundation #1763 (46113006168, job 140880496566), 622 passed, 53 skipped, 36 warnings; Dedicated #149 (46113006157, job 140880496424), 19+25+35 passed, both manifests, all 37 steps successful including backup/restore. Added four PostgreSQL cases for remaining four inventory categories, including two membership conflict variants rejected by existing deferred constraints. No guard bypass, actual retained data access or migration. E3.1 closure candidate pending CI; next E3.2 deterministic mapping classification. Overall 2/12; I02.3/4 blocker unchanged.


### I02/E3.1 accepted; E3.2 pending mapping planner

All CI at 2f108c8e503ae9992d94a02b2942f72d14421e5e verified: Foundation #1764 (46113584767, job 140882304089), 626 passed, 53 skipped, 36 warnings; dedicated #150 (46113584780, job 140882304203), 19+25+35, mandatory manifests verified; all 37 steps successful. E3.1 diagnostic inventory accepted. E3.2 implementation started with conservative deterministic read-only pending request planner, stable child UUIDv5, retained parent/actor/time, four integration cases. No fabricated timestamps, status updates, writes to retained data, guard bypass or new migrations. Existing items and ambiguous statuses still require classification/equivalence and atomic apply tests before E3.2 acceptance. CI pending. Overall 2/12; I02.3/4 blocker unchanged.


### I02/E3.2 — existing pending item equivalence

All CI at cfba102fe2e6a090a5f883b319a1e72aa9187eb2 verified: Foundation #1765 (46114018264, job 140883646903) 630 passed, 53 skipped, 36 warnings; dedicated #151 (46114018427, job 140883646938) 19+25+35, both manifests verified, all 37 steps successful. Planner now distinguishes exact existing deterministic pending child from conflicts, with five additional integration cases. Existing rows never rewritten. CI pending; no actual backfill, production data, guard changes or E4 cutover. Overall 2/12; I02.3/4 blocker unchanged.


### I02/E3.2 — historical evidence classification

All CI at 6649366cd566215eccb94c3799f7490ac5b08948 verified: Foundation #1766 (46118735268, job 140898287661) 635 passed, 53 skipped, 36 warnings; dedicated #152 (46118735564, job 140898288222) 19+25+35, both manifests, all 37 steps successful. Implemented historical fulfillment evidence counts and per-status review counts; added five synthetic PostgreSQL cases. No inferred receipt times or reason codes; no historical writes or migration. CI pending. I02.3/4 blocker unchanged, overall 2/12.


### I02/E3.2 — bounded additive backfill implementation

All CI at 8fa906f6d6033aafd8f9d8730baf1dbc5fdac5a2 verified: Foundation #1767 (46119135036, job 140899552116) 640 passed, 53 skipped, 36 warnings; dedicated #153 (46119135044, job 140899552215) 19+25+35, both manifests verified, all 37 steps successful. Implemented atomic maintenance-only pending child backfill, conflict refusal, repeat no-op and outer rollback tests. Limit further E3 depth to migration safety requirements; no general historical repair engine. New CI pending. No actual retained database access, no migration activation, no guard bypass. Overall 2/12, E3.1 accepted, E3.2 candidate pending CI, I02.3/4 blocker unchanged.


### I02/E3.3–E3.5 — bounded cutover data gate

All CI at 75b8bf3c78783fc706eedd38daf6f3cf933004a2 verified: Foundation #1768 (46119555440, job 140900826862), 644 passed, 53 skipped, 36 warnings; dedicated #154 (46119555462, job 140900826888), 19+25+35 passed, both manifests verified, all 37 steps successful. Accept E3.2 supported additive backfill component only. Reuse E3.1 inventory and E3.2 plan in consolidated read-only data gate with two integration cases, no automatic historical repairs. Pending CI. Actual retained data disposition, E4 integration and DB3 remain open. I02.3/4 blocker unchanged, overall 2/12.


### I02/E3 components verified; E4.1 started

All CI at d0f22fa49796f9311f6efbf4766523de42a2a2d4 verified: Foundation #1769 (46119972411, job 140902119748), 646 passed, 53 skipped, 36 warnings; dedicated #155 (46119972448, job 140902119749), 19+25+35, both manifests verified, all 37 steps successful. E3 software components complete within bounded scope; retained-data gate remains. Started E4 with pure target route and per-object responsibility rules per explicit 2026-11-27 owner confirmation in UX-08-06. Added 12 unit cases. No DDL, runtime wiring, production access or guard weakening. DB3 still open; I02.3/4 blocker unchanged. CI pending. Overall 2/12.


## E4 — target manifest and receipt progress

Verified 79b0fd1ef5968253caff05f8633d28097a6650d2: Foundation #1770 (46120382821, job 140903367453) 658 passed, 53 skipped, 36 warnings; dedicated #156 (46120382825, job 140903367369) 19+25+35, both manifests, all 37 steps successful. Added target manifest validation: ordinary final handover requires unique nonempty box-only set; P09 draft requires one parent and exact complete extracted card/item set, no duplicates or boxes. Per-object effective receipt progress separates none/partial/all without assuming ordinary discrepancy closure. 19 unit scenarios pending CI. Pure domain component, not DB enforcement; caller must verify fully processed parent and effective receipt facts under locks. No live schema change. I02 scope is E2–E4 only per UX-09-06A; E5–E7 are outside this package. Next coupled persistence constraints; DB3 and retained data gate still open.


## E4 — executable SQL manifest boundary

Verified 4c235ce78d312db6b34791e57533733db692a6c4: Foundation #1771 (46120881020, job 140904895939) 677 passed, 53 skipped, 36 warnings; dedicated #157 (46120881051, job 140904896000) 19+25+35, both manifests, all 37 steps successful. Added candidate PostgreSQL function validating route, manifest type, exact extracted item set, parent/card links and reservations; eight integration cases execute actual SQL in rollback-only Foundation transactions. Function not yet installed in Alembic or wired to production guards. Legacy guards unchanged. Parent processing status, effective physical pointers, receipt transitions, correction/discrepancy closure and coupled DDL remain required. I02 only E2–E4. CI pending; no real data access. I02.3/4 blocker unchanged.


## E4 — candidate SQL receipt and transport pointer checks

Verified 21c1a41b349c6d8d3fe641b56d9fb90095126824: Foundation #1772 (46121328915, job 140906300424) 685 passed, 53 skipped, 36 warnings; Dedicated #158 (46121328881, job 140906300304) 19+25+35, both manifests, all 37 steps successful. Added candidate per-object receipt validator for both routes: actor/time pairing, handover chronology, outstanding box/card transit pointer, P09 item identity/status/reservation and shipment receipt progress. Historical received objects may move later; do not bind current location permanently to an old receipt. Four ordinary draft/negative integration cases pending CI. Positive post-handover target cases require the coupled replacement of legacy manifest and receipt guards; not simulated by disabling them. Ordinary discrepancy closure, effective correction projection, target parent lifecycle, route-aware card membership and activation remain open. No Alembic activation, no real data access. I02.3/4 blocker unchanged.

## E4 — additive installation of PostgreSQL validators

Verified 2a900d73d20cd79ed09d7ed25cca1e61a6131ed1: Foundation #1773 (46121705204, job 140907442587), 689 passed, 53 skipped, 36 warnings; dedicated #159 (46121705203, job 140907442469), 19+25+35, both manifests, all 37 steps successful. Revision 0016_target_validators installs both previously tested functions with frozen SQL and explicit PUBLIC execute revoke. No trigger replacement, no constraint removal, no data mutation. Integration tests now exercise installed functions rather than creating test copies. Manifest predicate excludes non-reserving draft tombstones per approved parent composition rule. Actual target activation, lifecycle, pointer and correction guards remain open. CI pending. I02.3/4 blocker unchanged. Scope E2–E4 only.


## Fixed E4 checklist (owner confirmed; no further subdivision)

| ID | Task | Component status |
|---|---|---|
| E4.1 | Транспортная ответственность | CI verified |
| E4.2 | Доменная модель манифестов и приёмки | CI verified |
| E4.3 | Серверные ограничения манифестов | Installed validators verified at 0016; activation belongs to E4.4/E4.5 |
| E4.4 | Связи, резервирование и приёмка на уровне БД | In progress |
| E4.5 | Согласованная миграция и итоговые тесты | Pending |

Three of five components verified; not an effort estimate or E4 acceptance. Migrations and commits are evidence, not new checklist items. E4.5 must integrate E3 data gate and prove coupled activation, including rollback/restore. No additional E4 tasks.

Verified fc9db87c51e9bbf794b69c0f648bce86b7bb34d4: Foundation #1774 (46122092471, job 140908605567) 689 passed, 53 skipped, 36 warnings; Dedicated #160 (46122092475, job 140908605546) 19+25+35, both manifests, all 37 steps successful. E4.3 installed component verified. E4.4: revision 0017 adds actual history guard for request item identity, original addition facts, deletion and draft tombstones; six integration cases pending CI. Does not yet enforce target lifecycle or complete reservation/receipt constraints. No legacy guards weakened. E4.5 coupled activation remains required. I02.3/4 prior blocker unchanged. No actual retained-data access.


Verified dff04e5abbb81f5e6e28e9e80dd578fd3870c4df: Foundation #1775 (46122484463, job 140909794150), 695 passed, 53 skipped, 36 warnings; Dedicated #161 (46122484475, job 140909794152), 19+25+35, both manifests, all 37 steps successful; backup/restore successful. E4.4 revision 0018 installs the target parent/item reservation consistency validator. It checks target status compatibility, reservation retention through partial receipt and exception outcomes, and nonempty submitted/processing/completed composition. The existing unique active-card index remains in force. Missing-parent boundary test added; positive target lifecycle and deferred activation on both parent and item changes must be verified in E4.5 against the coupled schema. No legacy constraint weakened. I02.3/4 blocker unchanged. CI pending.


Verified e456ac92662a2cdcd0a17ebd316cc1a386c1e302: Foundation #1776 (46122872918, job 140910975407), 696 passed, 53 skipped, 36 warnings; Dedicated #162 (46122872943, job 140910975423), 19+25+35, both manifests, all 37 steps successful. E4.4 revision 0019 connects the installed reservation validator to deferred parent/item triggers, and freezes item composition outside draft for target statuses. Transitional legacy gate retained until E4.5; four installed-trigger integration cases exercise cancellation, atomic reservation release and rejection/rollback. Target-only active statuses still require coupled parent DDL, and manifest/receipt integration is outstanding. No legacy constraints removed. I02.3/4 blocker unchanged. CI pending.


Verified 5cec183f6b22d5d2ddd3f8457edd2ee09833a567: Foundation #1777 (46123314772, job 140912310994), 700 passed, 53 skipped, 36 warnings; Dedicated #163 (46123314766, job 140912311241), 19+25+27 passed, 8 failed in I02 due to SQLSTATE 42501 on archive_requests in the new invoker trigger. Revision 0020 fixes execution context of the two trigger-only routines using their owner, fixed pg_catalog/pg_temp search path and no PUBLIC execution. No runtime privileges added, no existing guards disabled. Added catalog regression test; existing dedicated I02 cases must pass again. E4.4 remains in progress; E4.5 and prior I02.3/4 blocker unchanged. CI pending.


Verified b2efc8d61b66b162586d27d36855c93f249daf85: Foundation #1778 (46123736234, job 140913622735), 701 passed, 53 skipped, 36 warnings; Dedicated #164 (46123736312, job 140913623194), 19+25+35, both manifests, all 37 steps successful. Revision 0021 wires existing P09 manifest and receipt validators into deferred parent, item, shipment and manifest mutations, with fixed owner execution context, and checks linked fulfillment status and reverse coverage of issued/completed items. Transitional gate deliberately leaves legacy parents unaffected; target positive lifecycle, old/new link changes, physical pointer mutation coverage, ordinary shipment constraints and correction projection still require coupled activation. Added negative installed-trigger rollback case. No runtime grants or old guard removals. CI pending; I02.3/4 blocker unchanged.


Verified b9b23ed61c559831443c8c682d592bf49146f279: Foundation #1779 (46124193977, job 140915008340), 702 passed, 53 skipped, 36 warnings; Dedicated #165 (46124194029, job 140915008622), 19+25+35, both manifests, all 37 steps successful. E4.4 revision 0022 adds installed immutable fulfillment link and original object receipt guards; two synthetic integration cases cover clearing/replacing an established link. Original receipt positive and correction scenarios require coupled E4.5 activation; old draft-only and pointer guards remain active. No privileges expanded. Ordinary shipment target pointer/receipt integration still outstanding; E4.4 not accepted. I02.3/4 blocker unchanged. CI pending.


Verified b5c98f7b09ba8e5be731d52290155bcf67c69fe8: Foundation #1780 (46124890861, job 140917219015) 703 passed, 1 failed, 53 skipped, 36 warnings; backup/restore skipped after failure. Dedicated #166 (46124890868, job 140917218823) 19+25+35, both manifests and all 18 steps successful. Failure was an E3 synthetic fixture attempting to create a new fulfillment link after handover, now correctly rejected by revision 0022. Adjusted fixture to retain both shared-legacy/conflicting-link inventory coverage (link set in draft) and explicit negative late-link test with savepoint rollback. No production guard or migration changed. CI pending. E4.4 remains in progress; I02.3/4 blocker unchanged.


Verified 1307eb047ef2ceab6604727249eb78851bd06298: Foundation #1781 (46125290318, job 140918433125), 705 passed, 53 skipped, 36 warnings; Dedicated #167 (46125290317, job 140918433184), 19+25+35, both manifests and all 37 steps successful. E4.4 revision 0023 installs route-aware transport evidence and a replacement deferred pointer trigger function: ordinary card evidence derives from active box membership, P09 from exact item/card/parent manifest; leaving transit requires individual receipt. One integration test covers draft, handed-over box/card and unrelated card evidence. Trigger replacement and removal of legacy FK remain coupled E4.5 work; receipt correction projection and membership history at receipt require integration tests. No legacy constraints removed or privileges expanded. CI pending. I02.3/4 blocker unchanged.


Verified 052e7744ce24b7b381ed544a68a8e37cd913b02c: Foundation #1782 (46126135617, job 140921039807), 706 passed, 53 skipped, 36 warnings; Dedicated #168 (46126135619, job 140921039641), 19+25+35, both manifests, all 37 steps successful. Added executable transactional transport DDL rehearsal (no Alembic activation): replacement of card manifest FK and both pointer guards, partial P09 state/handover constraints, existing pointer precheck under locks, catalog rollback test. This is only a component of E4.5; no deployment entry point, no claim that the parent/manifest switch is complete. Remaining coupled parent, manifest, receipt and correction constraints must be integrated before any commit of target DDL. I02.3/4 blocker unchanged. CI pending.


Verified 4aab3ddd8982ca89d50ae6343b45a69fce01a4ce: Foundation #1783 (46138266723, job 140958324429) 707 passed, 53 skipped, 36 warnings; Dedicated #169 (46138266802, job 140958324123) 19+25+35, both manifests, all 37 steps successful. Added coupled ordinary manifest/transport DDL rehearsal on empty synthetic history and two-box sequential receipt integration test with no duplicate card manifest. Rehearsal rejects nonordinary routes; transaction must roll back. Not an Alembic migration or production-ready switch. P09 parent schema, discrepancy closure, effective corrections, route transitions and E3 gate remain outstanding. I02.3/4 blocker unchanged. CI pending.


Verified 61509f523c7cb7affa3efc8452d2b0c7f84df13c: Foundation #1784 (46144613617, job 140977784685), 708 passed, 53 skipped, 36 warnings; Dedicated #170 (46144613614, job 140977784482), 19+25+35, both manifests and all 37 steps successful. Added grouped P09 rehearsal composed with ordinary transport DDL, target parent states and transition guard, partial shipment transition, and two-card receipt scenario retaining both reservations until final parent completion. Test uses synthetic extracted cards and direct SQL, not application commands or extraction provenance proof. Empty-history rollback-only rehearsal; retained data gate, full lifecycle, correction and discrepancy closure still outstanding. No Alembic activation or real DB change. CI pending; I02.3/4 blocker unchanged.


Verified 0f32675a89dd80cfe7f6c99ee3ae8771cd34ebca: Foundation #1785 (46145063516, job 140979166222), 709 passed, 53 skipped, 36 warnings; Dedicated #171 (46145063500, job 140979166363), 19+25+35, both manifests, all 37 steps successful. Coupled P09 positive two-card receipt rehearsal verified. Added parent/fulfillment consistency at deferred boundary in rehearsal, rejects issued/completed items without real handover and outstanding extracted items after handover. Three synthetic tests cover all-not-found closure, submitted cancellation, rejection/rollback of fictitious completion. No change to Alembic head, no real data change. Effective correction projection, discrepancy closure, retained-data gate and protected commands remain open. I02.3/4 blocker unchanged; CI pending.


Verified 34a6c85ba284068661f448695c31ca468ecf43ee: Foundation #1786 (46145607226, job 140980870579), 712 passed, 53 skipped, 36 warnings; Dedicated #172 (46145607220, job 140980870603), 19+25+35, both manifests, all 37 steps successful. Added ordinary discrepancy recording and closure guards to rollback-only coupled rehearsal: missing outstanding manifest box, extra not in manifest (unknown allowed), immutable original fact, lock shipment, block closure while unresolved. Parameterized ordinary receipt integration covers missing and extra, rejects invalid extra and history deletion, verifies unchanged manifest/pointers and closure rejection after all receipts. No resolution semantics invented: all discrepancy facts remain unresolved until approved resolution projection; correction projection and Alembic switch still open. CI pending; I02.3/4 blocker unchanged. Remaining test count is engineering estimate, not a fixed manifest.


Verified 709acc1bf16a8c82c2d6554a777116688a98dfb0: Foundation #1787 (46146077105, job 140982327163), 714 passed, 53 skipped, 36 warnings; Dedicated #173 (46146077113, job 140982327121), 19+25+35; all 37 steps and both manifests successful. Implemented missing-box resolution derived from subsequent receipt of the exact expected box, with receipt timestamp no earlier than discrepancy, without changing original discrepancy. Updated integration scenario to reject closure after first receipt and allow after late receipt; history equality verified; extra-box closure remains blocked pending resolution contract. Rollback-only rehearsal, not protected event-writing command or Alembic activation. Correction effective projection remains open; I02.3/4 blocker unchanged. CI pending.


Verified c88cdcae5215a600ebbb6b1582431c4baacff582: Foundation #1788 (46146631955, job 140984006591), 714 passed, 53 skipped, 36 warnings; Dedicated #174 (46146631970, job 140984006641), 19+25+35, both manifests and all 37 steps successful. Added pure effective box receipt projection over validated historical receipt/correction facts and separately supplied explicit invalidations; correction alone does not invalidate, repeated receipt requires prior invalidation and correction. Five unit cases. No persisted invalidation contract or protected write command yet, no changes to custody/location/placement or original facts; not wired to SQL closure. Extra discrepancy resolution remains open, I02.3/4 blocker unchanged. CI pending.


Verified 501f2547b0a1ce818dbfc8702ccd60398e18768e: Foundation #1789 (46147065372, job 140985342203), 719 passed, 53 skipped, 36 warnings; Dedicated #175 (46147065390, job 140985342503), 19+25+35, all 37 steps and both manifests successful. Revision 0024 adds explicit immutable invalidation evidence linked to receipt/correction events and exact ordinary box manifest, with no automatic custody or placement effects. Catalog test added. This is additive evidence storage only: no runtime writer grant intended, no compensation policy or effective SQL receipt switch yet. Positive/negative persisted evidence and ACL integration still required. I02.3/4 blocker unchanged. CI pending.


Verified 0297a25e6ac3570040fcc2be75dd5289a0e03144: Foundation #1790 (46147726755, job 140987343697), 720 passed, 53 skipped, 36 warnings; Dedicated #176 (46147726717, job 140987343699), 19+25+35, all 37 steps and both manifests successful. Extended ordinary coupled rehearsal with persisted receipt/correction/invalidation roundtrip, wrong box rejection, duplicate rejection, immutable invalidation, unchanged manifest and box, and effective projection using persisted invalidation IDs. Synthetic reason only; not a production authorization or compensation command. Existing receipt metadata and closure remain unchanged; SQL effective projection integration still needed. I02.3/4 blocker unchanged. CI pending.


Verified 77af76c6b8edc205603e6bda2193691265c9a61e: Foundation #1791 (46148157965, job 140988652807), 721 passed, 53 skipped, 36 warnings; Dedicated #177 (46148157952, job 140988653147), 19+25+35, all 37 steps and both manifests successful. Coupled rollback-only rehearsal now derives effective ordinary box receipt from immutable first receipt, explicit invalidation and subsequent receipt event; blocks new closure with invalidated receipt and uses effective time for missing-box resolution. Extended persisted correction test to prove rejected closure, synthetic repeat receipt, successful closure and unchanged historical manifest. This is a restricted read/closure rehearsal, not a protected repeat command, not proof of physical return, no reopening already closed shipment, no repeat invalidation contract or automatic movement. Extra discrepancy resolution, effective lifecycle after closure and final Alembic activation remain open; I02.3/4 blocker unchanged. CI pending.


Verified d3c61522186da4de392570af2f3683adf88f12ae: Foundation #1792 (46148623250, job 140990054525), 721 passed, 53 skipped, 36 warnings; Dedicated #178 (46148623264, job 140990054362), 19+25+35, all 37 steps and both manifests successful. Integrated actual E3 review into grouped coupled rehearsal under locks on inventory relations before DDL; rejects unresolved inventory without schema change. Two tests: mocked conflict gate and real coupled catalog rollback. Existing synthetic workflow rehearsals now invoke actual E3 review. Empty-history limitation remains, no production Alembic activation. Extra-box outcome and closed/repeated correction lifecycle unresolved; I02.3/4 blocker unchanged. CI pending.


Verified d81199d988921cd21757f138d1a76b6673c59586: Foundation #1793 (46149096437, job 140991496547), 723 passed, 53 skipped, 36 warnings; Dedicated #179 (46149096426, job 140991496704), 19+25+35, all 37 steps and both manifests successful. Added immediate route boundary in full grouped rehearsal, rejecting branch/CO direct routes, unlinked P09, ordinary linked requests and retired exception state. Three negative draft-route cases added. No production activation; legacy enum removal, extra discrepancy resolution, closed/repeated correction lifecycle and retained-data disposition remain open. I02.3/4 blocker unchanged. CI pending.


Verified eff10f2440da5a6b89d9176fa9e4f85c07d4f10c: Foundation #1794 (46149664479, job 140993331957), 726 passed, 53 skipped, 36 warnings; Dedicated #180 (46149664572, job 140993332057), 19+25+35, all 37 steps and both manifests successful. Full grouped rehearsal now also replaces declarative shipment status/handover/incident metadata checks to prohibit exception and all incident metadata. Physical columns retained for coordinated application retirement, no existing history erased. Added catalog and negative insertion integration case. No production Alembic activation, retained-data disposition and closed/repeated receipt correction and extra-box resolution remain open. I02.3/4 blocker unchanged. CI pending.


Verified 690d0f278bf08f75712afb7840b74e4851333caf: Foundation #1795 (46150165107, job 140994845116), 727 passed, 53 skipped, 36 warnings; Dedicated #181 (46150165105, job 140994844864), 19+25+35, all 37 steps and both manifests successful. Coupled empty-history rehearsal removes obsolete single-card parent reservation index, keeps item reservation uniqueness, and rejects legacy parent result fields; added rollback and negative metadata test. Legacy columns remain for coordinated application conversion. Reviewed approved extra-box rule: further disposition explicitly not predetermined; no invented resolution or automatic custody. Production activation, closed/repeated correction lifecycle, retained history disposition and I02.3/4 blocker remain open. CI pending.


Verified f7019a7a3ea847af1434a830a36f9506440040fd: Foundation #1796 (46150626912, job 140996270761), 728 passed, 53 skipped, 36 warnings; Dedicated #182 (46150626953, job 140996270576), 19+25+35, all 37 steps and both manifests successful. Consolidated existing transport, ordinary and grouped DDL into synchronous migration-compatible functions shared with async rehearsals; E3 sync and async paths share the mapping/review algorithm. Added actual Alembic Operations connection integration and rollback test. No new E4 checklist tasks. No automatic head activation: old application writers are incompatible and retained-history gate remains; protected discrepancy/correction commands belong to I05, P09 commands to I07. I02.3/4 prior blocker unchanged. CI pending.


Verified 5682fc9b87d7a04c083b22c04b99b597b9253b80: Foundation #1797 (46151244564, job 140998140693), 729 passed, 53 skipped, 36 warnings; Dedicated #183 (46151244546, job 140998140518), 19+25+35, all 37 steps and both manifests successful. Prepared candidate 0025_workflow_cutover outside active versions directory, with real Alembic upgrade entry and explicit restore-only downgrade boundary. Existing integrated rollback test now executes candidate revision upgrade via Operations.context. No active revision change or production activation; existing application incompatibility, retained history clearance and I02.3/4 remain gates. No new E4 tasks. CI pending.


Verified 638a74082bc8bfaf176fb13a7757f016f97ee737: Foundation #1798 (46151629564, job 140999309322), 729 passed, 53 skipped, 36 warnings; Dedicated #184 (46151629556, job 140999309126), 19+25+35, all 37 steps and both manifests successful. E4.5 adds committed candidate 0025 upgrade via an isolated temporary Alembic graph under dedicated migrator and pre-upgrade snapshot restoration into a separate CI database, including version, ownership and legacy/target catalog checks. Active migration graph unchanged; no production activation, no real data. Empty workflow history only; retained-data disposition and application coordination remain gates. No new checklist tasks; I02.3/4 blocker unchanged. CI pending.


CI at 53e95119b291de6ea5c1017ed024f8843350f50a: Foundation #1799 (46152241620, job 141001192773), 729 passed, 53 skipped, 36 warnings and backup/restore successful. Dedicated #185 (46152241605, job 141001192495): mandatory 19+25+35 passed, new E4 committed upgrade/restore step failed before 0025 at pg_dump output path because the containerized PG16 client only mounts MEDARCHIVE_BACKUP_DIR. Fixed new CI step to create/export a dedicated mounted temporary directory, verify nonempty dump and pg_restore catalog, retain actual upgrade and restore checks. No weakening of assertions, no changes to runtime or active revision. E4.4/E4.5 remain pending final evidence; retained-data and I02.3/4 gates unchanged. CI pending.


E4 isolated implementation closure evidence: 3ecb6cc45ba7046170642ea78af977cc9c2c4e82, Foundation #1800 (46152721574, job 141002624482), 729 passed, 53 skipped, 36 warnings; Dedicated #186 (46152721541, job 141002624432), 19+25+35, both manifests and all 38 steps successful, including actual committed candidate 0024→0025 and pre-upgrade snapshot restore. E4.4/E4.5 isolated candidate verified; no production or retained-history acceptance, candidate remains outside active graph, I02.3/4 downgrade and retained-data clearance remain open. No new E4 tasks. Proceed with independent I03 administration implementation only, not full I02 acceptance or deployment authorization. First I03 slice restricts new/updated PostgreSQL user roles to four approved roles, removes viewer from admin role options, adjusts existing functional tests to exercise supported roles and rejects viewer in validation. Existing stored viewer identities are not silently remapped or deleted; schema/auth retirement and retained-data reconciliation remain separate. CI pending.


I03 courier directory: baseline 5b3565d401c6fc157645a552a18c0f54ef0b9d73 verified Foundation #1801 (729 passed, 53 skipped, 36 warnings) and Dedicated #187 (19+25+35 passed), all 38 steps successful. Stop collecting courier phone in PostgreSQL admin form/service, remove phone from new admin event payload, directory sorting/display and shipment detail display; regression assertions verify obsolete form field is not persisted or rendered. Retain legacy DB column and existing historical values pending coordinated retirement, no destructive change. Rename/snapshot, uniqueness, deactivation rules and authoritative security audit remain within I03. CI pending.

I03: CI at 2ccf5d009138123b07e40ba7f6ec67da701e28e9 Foundation 46154291623: 728 passed, 1 failed, 53 skipped, 36 warnings; obsolete browser expectation #courier-phone. Dedicated 46154291561: 19+25+35 passed, all steps successful. Updated browser contract to require phone absence. Implement approved courier deactivation with existing assignments retained, new assignments rejected by existing workflow guard; updated real PostgreSQL workflow and HTML regression tests. CI pending. No roadmap changes.

I03: CI at 5d089864c61680ef62e8a407d20919ed419bb6e9: Foundation 46154782978 (729 passed, 53 skipped, 36 warnings), Dedicated 46154782976 (19+25+35 passed); all 38 steps successful. Implement courier rename, normalized uniqueness including inactive entries, admin UI/API and authorization regression coverage, retain previous names in existing transactional audit events and capture assignment name in new shipment.created events. Shipment list/detail use recorded assignment name where available; legacy assignments without snapshot retain existing fallback, no fabricated history. Authoritative AdminSecurityAudit and legacy phone schema retirement remain open. CI pending. No new roadmap tasks.

I03: CI at 69861adea8048d06d5074377a97e963b15f252f2 Foundation 46155280158: 728 passed, 1 failed, 53 skipped, 36 warnings; courier API integration test lacked distinct API authorization dependency override. Dedicated 46155280073: 19+25+35 passed, all steps successful. Corrected test setup only; enforce approved prohibition on administrative self-profile/password/role/status changes at service boundary. CI pending. No new roadmap tasks.

I03: CI at a039135fd6eb345ab0377f3be4b28bdce18016f5: Foundation 46155754133 (729 passed, 53 skipped, 36 warnings), Dedicated 46155754099 (19+25+35 passed); all 38 steps successful. Add transactional per-user session generation; PostgreSQL rejects missing/stale session or credential version; role/scope/status/password changes revoke prior tokens, including after reactivation. Existing session cookies must be renewed after deployment. New additive revision 0024a_admin_sessions, candidate 0025 remains outside active graph, its parent and existing verification baseline follow additive head. No E4 expansion. CI pending.

I03: CI at 27e1436047f1d55bc81dc0ff3032cc3ed24232e2: Foundation 46156378189 (729 passed, 1 failed, 53 skipped, 36 warnings); old UI test incorrectly expected pre-deactivation session resurrection; corrected to require fresh token. Dedicated 46156378190 (19+25+35 passed), all steps successful. Implement explicit card_correct grant/revoke for another active user, no self grant, current grants and atomic separate append-only security audit; HTML and API management. New additive revision 0024b_admin_permissions, 0025 remains candidate. Other existing administrative audit paths/read migration and remaining approved permissions are not yet switched. CI pending. No roadmap expansion.

I03: both CI runs at fd35952 succeeded (Foundation 46157124955, Dedicated 46157125013). Added dashboard_view management for active CO/archive users, reused the existing permission service and audit; grant/revoke regression test covers both codes, self-grant, inactive target and session revocation. Dashboard enforcement remains I09; existing audit read migration and credential workflow remain open. CI pending.

I03: both CI at 8674448 succeeded. Implement separate administrative temporary-password reset with own-password reauthentication and shared throttle, session revocation, mandatory first password change and atomic security events; remove direct password editing in admin HTTP routes. Additive revision 0024d_password_reset. Candidate remains inactive. CI pending; credential workflow integration tests and audit read switch remain open.

I03: CI at 21a3a95: Foundation 46158301755 (730 passed, 1 failed, 53 skipped, 36 warnings); Chromium accessible-name check on collapsed password reset button. Dedicated 46158301713 succeeded. Add explicit accessible name and credential reset/mandatory change integration test with disposable rollback fixture. CI pending. No new scope.

I03: both CI at 5a6a004 succeeded (Foundation 46158911248, Dedicated 46158911245). Administrative journal now includes new security events through transitional union with existing legacy admin history; new events displayed via explicit field allowlist. Legacy writers and historical migration remain to complete before final audit cutover. No additional scope. CI pending.

I03: both CI at 13e1adf passed. Administrative directory/user mutation writer now records AdminSecurityAudit instead of DomainEvent; additive revision 0024e_admin_audit supports non-user targets and legacy nullable actor. Existing history remains readable in transitional union without rewriting. Updated integration assertions and allowlisted new event display. Historical migration and remaining admin/auth event paths still open; CI pending.

I03: CI at 2431073: Dedicated 46160096002 success; Foundation 46160095998: 731 passed, 1 failed, 53 skipped. Correct stale shelf-update audit assertion. Revision 0024f_audit_history copies historical admin events with unique source ID, verifies exact row correspondence, preserves source records, and suppresses duplicate read results. Legacy payload rendering no longer exposes raw JSON; remaining legacy writers and authentication events are still open. CI pending.

I03: CI at a17824e both green (Foundation 46160622036, Dedicated 46160622034). Add required successful-login audit in authentication transaction before cookie issuance, best-effort bounded explicit logout audit, no failed-login records. Unit regression covers successful login event and failed commit preventing session issuance. CI pending. No scope expansion.

I03: CI at 43d3fc4: Dedicated 46161042499 success; Foundation 46161042478: 733 passed, 53 skipped, one Chromium fixture teardown error due to immutable login audit FK. Use unique synthetic login names and deactivate test accounts/branch instead of deleting audited identities. No changes to production audit constraints. CI pending.

I03: both CI at 6d14dc4 green. Added shared administrator password reauthentication for admin role assignment and activation, new admin accounts start inactive, explicit role-change audit. Existing four roles retained. CI pending.

I03: CI at a4f00c4: Dedicated 46162097350 succeeded; Foundation 46162097326: 732 passed, 1 failed, 53 skipped. Updated last-admin/API regression to exercise required password confirmation, incorrect password denial, successful activation and promotion, role-change audit and session invalidation. Preserve audited synthetic identities by deactivation. CI pending; package acceptance not yet recorded.

I03 core implementation checkpoint: 521510bd7b821cd201bcdec34618257e4fcd0772, Foundation 46162565251 and Dedicated 46162565282 both successful. User lifecycle, directories, explicit grants, session/password flows and audit have passing regression coverage. Full formal acceptance remains qualified: separate-connection concurrency evidence and remaining protected-command/cutover gates are not established by green CI alone; I02.3/4 and retained-data gates unchanged. Proceed with independent I04 slice, no deployment authorization. I04: replace QR confirmation in branch packing with atomic registration+membership, neutral same-box rescan, preserve legacy confirmation URL as alias, update integration regression. No new requirements. CI pending.

I04: c994e13 CI both green (Foundation 46164053741, Dedicated 46164053725). Add manual card registration inside branch packing, visible-name review and confirmation, unique number rejection, optional phone, atomic registration and membership via existing workflow. Integration regression added. Separate registration and search remain next. CI pending.

I04: 5de4ae6 both CI green (Foundation 46164682822, Dedicated 46164682796). Add separate branch registration page and QR/manual submissions using existing intake service; no box membership, same duplicate review, branch access, dashboard and packing links. Extend HTTP integration regression. Next: packing lookup and add existing card; CI pending.

I04: 35adce2 both CI green (Foundation 46165228014, Dedicated 46165227887). Add packing-context lookup by name, card number or phone, only available local unpacked cards, and add-existing action through existing shipment workflow. Extend integration regression for lookup and duplicate membership. General search remains separate and next. CI pending.

I04: 5c0806a both CI green (Foundation 46165815372, Dedicated 46165815331). PostgreSQL general search now uses ordered name prefixes, case/е-ё/whitespace normalization, name/number ordering without top-N, visible card number/DOB/phone, escaped highlighting and stale-response suppression. Packing lookup unchanged; legacy SQLite UI retained until I10. Update scoped HTTP regression. CI pending.

I04 core checkpoint: 981e6da both CI green (Foundation 46166335112, Dedicated 46166335190). Core intake, packing and search implemented; formal package acceptance remains qualified (protected DB commands/cutover, separate-connection concurrency and full HID/browser evidence not established by green CI). Proceed with independent I05 ordinary shipment slice; no deployment authorization. I05: restrict branch transfer UI/HTTP to archive and allow multiple nonempty boxes in one atomic handover through existing workflow; remove courier phone from selection. Existing direct handover remains transitional; draft lifecycle, CO route alignment and per-box receipt still open. CI pending.

I05: 0602b9f Dedicated 46166827981 green, Foundation 46166828032 failed (732 passed, 1 failed, 53 skipped), expired fixture objects after rejected route rollback. Refresh fixture objects. Implement branch draft creation, list own drafts, cancel and separate handover using existing workflow; enforce author on draft mutations. Legacy direct confirm remains transitional. Draft edit and CO integration next. CI pending.

I05: b935b43 both CI green (Foundation 46167346956, Dedicated 46167347336). Add author-scoped atomic box draft editing and courier replacement, retain existing inactive assignment, record final courier snapshot at handover, update branch draft UI and integration regression. CO draft integration and receipt remain next. CI pending.

I05: 94a6954 both CI green (Foundation 46167820141, Dedicated 46167820172). Apply existing box draft workflow to CO→archive, restrict ordinary CO HTTP dispatch to packed boxes and archive target, reuse branch template controls, extend full logistics regression. Legacy direct confirm remains transitional. Receipt next; CI pending.

I05: 848f1a6 Dedicated 46168312875 green; Foundation 46168312883 failed (729 passed, 4 failed, 53 skipped). Restore external-custody denial and central empty-state CSS marker. Implement ordinary archive per-box receipt using existing ShipmentBox receipt fields; final closure on last box, no auto-placement, repeat receipt neutral. Full cycle HTTP regression uses per-box endpoint. Multi-box partial receipt regression, discrepancy and correction remain open. Legacy whole-receipt path retained transitional. CI pending.

I05: 0602db9 Dedicated 46168810670 green; Foundation 46168810646 failed (731 passed, 2 failed, 53 skipped). Add narrow revision 0024g for ordinary box receipt metadata and partial transit consistency, preserve legacy manifest snapshot and closure checks, restore CO empty-state text, extend logistics cycle to two boxes. CI pending. Discrepancy/correction and final target cutover remain open.

I05: cf5a6bf Foundation 46169450469 green; Dedicated 46169450424 failed due to candidate 0025 still pointing to 0024f, causing two heads when copied for rehearsal. Rebase candidate dependency to 0024g without activating it. Add ordinary receipt discrepancy recording for missing and known extra boxes, receipt-page history, missing-box integration regression. No automatic movement or closure on discrepancy. Unknown extra box and correction remain open. CI pending.

I05: 86ae3fc Dedicated 46169867973 green; Foundation 46169867950 failed solely on outdated candidate dependency assertion (732 passed, 1 failed, 53 skipped). Update assertion, support unidentified extra boxes using nullable observed_box_id (no inventory creation), add integration regression, emit canonical shipment.box_received event for subsequent receipt correction. Correction command and effective closure still pending; CI pending.

I05: 6904cc5 both CI green (Foundation 46170352319, Dedicated 46170352355). Add scoped archive correction fact command, two proposed closed reason codes (wrong_box, erroneous_confirmation), detail history form, preserve original receipt and physical state; integration regression. Destination draft/cancelled hidden. This is historical correction only; effective invalidation/repeat receipt, discrepancy resolution/closure, exact reason/permission policy remain open. CI pending.

I05: fea6be4 Dedicated 46170875443 green; Foundation 46170875578 failed only on obsolete destination draft visibility assertion (732 passed, 1 failed, 53 skipped). Update regression to require 404 and hidden drafts for archive. Add discrepancy resolution history command and incoming UI; missing resolution requires actual receipt, extra confirmation preserves manifest and custody. Effective receipt invalidation/repeat and closure integration remain pending. CI pending.

I05: c57d80b both CI green (Foundation 46171380340, Dedicated 46171380328). Couple ordinary box shipment completion to all box receipts and resolved discrepancies under shipment lock; last discrepancy resolution triggers closure, legacy whole receipt cannot bypass discrepancy workflow. Full logistics test now verifies both unresolved and final closure. Effective correction/repeat receipt remains open; CI pending.

I05: 8bd5167 both CI green (Foundation 46171859041, Dedicated 46171859048). Add explicit archive reconfirmation of corrected receipt for boxes physically in archive, append new receipt event without changing first metadata or movement, UI and full-cycle regression. This is historical reconfirmation, not effective invalidation or reopening closed shipment; those remain target cutover dependencies. CI pending.

I05 checkpoint: ff322bf both CI green (Foundation 46172422808, Dedicated 46172422789). Operational ordinary shipment path implemented. Formal acceptance remains open for effective receipt invalidation/reopening and coordinated cutover; carry those explicit dependencies rather than expanding this iteration. Start I06 storage slice: 0024h removes nonempty shelf placement predicate; add atomic ordinary box move with active request guard and history, route/UI and full-cycle move regression. Candidate dependency and test aligned. CI pending.

I06: f7c5cb6 both CI green (Foundation 46172923087, Dedicated 46172923074). Add atomic batch placement/move using existing single-box commands, selected-box form controls, and full-cycle rollback/success regression. No migration. CI pending. Next: regroup selected cards between two boxes.

I06: a0866ae Dedicated green (46173372414); Foundation 46173372431 failed at final cycle.id assertion with MissingGreenlet after expected invalid batch rollback expired ORM objects. Batch rollback and subsequent move assertions passed. Explicitly refresh final assertion objects; no changes to production constraints. CI pending.

I06: e9df90c both CI green (Foundation 46216724644, Dedicated 46216724643). Implement single-source selected-card repack to existing archive box, preserving shelf placements and closing/opening cycles; migration 0024i permits archive membership changes on shelf while retaining shipment/history guards. Full-cycle repack regression and UI. Candidate dependency aligned. CI pending. Next: standalone refill UI and empty box unplace/writeoff verification.

I06: f7b1d3e Dedicated green (46217197176); Foundation 46217197182 failed (NameError in add_card_to_box and repack rejected). Correct misplaced placement predicates in add/remove/writeoff methods; preserve explicit unplaced writeoff guard. Add standalone empty-box refill form, empty-only unplace guard, and full-cycle unplace/writeoff assertions. CI pending.

I06: e42d1f8 Dedicated green (46217658461); Foundation 46217658456 731 passed, 2 failed on legacy shelf assumptions. Align affected service/admin regressions with approved repack/refill and empty-only unplace rules; verify duplicate membership, active-request repack rejection, refill preserving placement, shelf deactivation after repack/unplace. Hide unplace action for nonempty boxes. CI pending. Formal I06 acceptance remains pending; no new scope.

I06 checkpoint: 741aa22 both CI green (Foundation 46218083150, Dedicated 46218083141). Main storage operations verified; formal acceptance remains pending for previously recorded target dependencies. Start I07: grouped draft create/edit/submit service on existing target cutover rehearsal, reservation and author checks, history and integration test. Candidate remains inactive; legacy routes unchanged until coordinated switch. CI pending.

I07: 32fe637 both CI green (Foundation 46218593107, Dedicated 46218593130). Implement start_processing on target rehearsal: all positions extracted in one savepoint, source membership retained, last-card cycle and shelf placement closed, reservation retained, no shipment yet; integration test. Add IMPLEMENTATION-BACKLOG.md for all package residuals and return milestones. Candidate inactive; legacy routes unchanged. CI pending.

I07: 34a05b1 both CI green (Foundation 46219309126, Dedicated 46219309053). Add remove_item with actual return to box and retained reservation, restore_item with actual extraction and append-only history, auto-complete when all positions excluded and release reservations. Integration test. Not-found command still requires closed reason vocabulary; no invented codes. Update backlog. Candidate inactive; CI pending.

I07: 3d12af9 both CI green (Foundation 46219792444, Dedicated 46219792485). Implement single fulfillment draft covering all and only extracted positions, active courier and snapshot event, no physical movement, no duplicate draft or subsequent result edits; integration test. Not-found vocabulary still open. Courier change/handover/receipt remain next. Candidate inactive, CI pending.

I07: b877808 both CI green (Foundation 46220153392, Dedicated 46220153443). Add author-only courier reassignment and full manifest handover, preserve current assignment snapshot in candidate-only relation without reassignment history, no partial handover, retain parent processing. Test reassignment, subsequent courier deactivation and complete handover. CI pending. Candidate inactive; receipt and not-found vocabulary remain open.

I07: ec87907 both CI green (Foundation 46220571730, Dedicated 46220571729). Implement individual and atomic selected-item receipt, partial shipment status, retain all reservations until final receipt, close shipment and parent and release reservations on last receipt. Integration test covers invalid selection rollback and partial/bulk completion. Candidate inactive; explicit accounting responsibility integration and final event vocabulary remain cutover tasks. CI pending. Next: cancellation.

I07: c5d4929 both CI green (Foundation 46221005955, Dedicated 46221005943). Owner approved removal of the P09 not-found reason catalog on 2026-11-29; optional comment only, no writeoff or physical movement. Implement mark_not_found, preserve reservations until terminal parent, record event, use existing completion path, add integration regression. Update three governing documents and backlog. Other reason requirements unchanged. Candidate inactive; CI pending. Next: cancellation.

I07: 4424cdb both CI green (Foundation 46221456957, Dedicated 46221456979). Implement whole-request cancellation before handover, author-only CO draft cancellation, archive mandatory reason, atomic draft shipment cancellation and return of extracted cards to source or explicitly selected box, preserve exception results and release reservations. Add regression. Candidate inactive; CI pending. Next: UI and coordinated switch.

I07: f73fb11 both CI green (Foundation 46221851929, Dedicated 46221851993). Add target-schema-gated central grouped request page, name search, draft creation/edit/submit/cancel, own request list and item states. Existing /requests/new redirects only on target schema; legacy schema unchanged. Archive processing and CO receipt interfaces remain next; candidate inactive. CI pending.

I07: 37c07ae both CI green (Foundation 46222395043, Dedicated 46222395080). Add target-schema-gated archive queue and full request processing forms: start, exception/restore, return box selection, full draft, courier change, handover and whole cancellation. Existing archive /requests redirects only after target schema activation. No new business rules. Target archive and central UI functional integration tests and central receipt UI remain open. CI pending.

I07: 597edf9 both CI green (Foundation 46222844507, Dedicated 46222844608). Connect target-schema-gated CO receiving page to grouped receipt command, one or multiple selected cards, received/remaining states and partial shipment visibility; block legacy whole-shipment confirmation after target activation. All three primary grouped UI surfaces now implemented; dedicated HTTP integration and coordinated cutover remain open. Candidate inactive; CI pending.

### I07 — основная реализация завершена, окончательная приёмка отложена

94e2548: оба CI успешно завершены (Foundation 46223313395, Dedicated 46223313370). Серверные операции и три основных интерфейса реализованы. По согласованию с владельцем 2026-11-29 сквозной HTTP-тест переносится в I11 (B11-2), поскольку предыдущая попытка записи теста не состоялась. Тест не добавлен и не выполнен; зелёный общий CI не считается доказательством сквозной проверки целевых интерфейсов. Активация 0025, проверка существующих данных, интеграция групповых резервов B06-3, согласованная учётная ответственность и прочие открытые остатки остаются обязательными до выпуска. Основная реализация I07 завершена, окончательная приёмка не выполнена. Продолжить утверждённый план без расширения требований; открытые остатки сохраняются в реестре. Оценка продвижения по основным пакетам I00–I07: 8 из 12 (около 66,7%), не оценка готовности к выпуску.

I07 responsibility integration: 2a3271e both CI green (Foundation 46224293945, Dedicated 46224293910). Correct obsolete wording in readiness plan: actual handover transfers responsibility to courier on all three routes. Implement a current responsibility read projection using existing authoritative location/transit pointers and assigned courier; display in scoped card search, include partial receipt shipments in transit visibility, use historical handover name where present. No redundant mutable custody field or new migration. Extend ordinary route and grouped partial receipt integration tests. CI pending. Grouped reservations and coordinated 0025 activation remain open.

I07 grouped reservation integration: 538421e both CI green (Foundation 46225421618, Dedicated 46225421711). Ordinary packing, extraction, repacking, box placement/movement, boxed shipment preparation/handover and external custody check active grouped reservations. Grouped processing passes its own validated request identity to internal membership operations; other reservations remain blocked. Add integration regression for ordinary movement denial and release on cancellation. CI pending; 0025 remains inactive; final DB command/ACL integration remains in I10–I11.

I07 cutover preparation: 4a7cef5 both CI green (Foundation 46225896891, Dedicated 46225896925). Adapt ordinary handover and receipt services to target box-only manifest when installed, using locked active membership for receipt and retaining legacy compatibility before activation. Add actual target service regression under coupled DDL; no active schema changes. Target register/read paths and coordinated migration activation remain next. CI pending.

I07 target manifest read integration: adf29e1 both CI green (Foundation 46226643269, Dedicated 46226643281). Connect shipment register/detail and archive receiving to box-only manifest read projection, using existing card handover events for historical composition and current membership only for drafts. Add partial receipt label and extend target service test. CI pending; coordinated activation remains open.

I07 coordinated switch preparation: 778c427 both CI green (Foundation 46227044011, Dedicated 46227044004). Gate obsolete single-card request mutation and incident resolution HTTP endpoints on target schema; ordinary draft service allows only the two approved box routes after switch, grouped P09 remains separate. Preserve legacy regression before activation. CI pending. Active Alembic head remains 0024i until coordinated test transition; 0025 not yet activated.

I07 coordinated schema activation: b424ca1 both CI green (Foundation 46227479348, Dedicated 46227479394). Promote 0025_workflow_cutover to active Alembic versions. Preserve E3 gate and restore-only downgrade policy. Historical synthetic regression fixtures explicitly remain on 0024i; target transactional rehearsals retained; Foundation now additionally upgrades an independent clean target database and verifies revision/table; Dedicated validates active upgrade and pre-cutover restore. No operational database touched. CI pending; committed-target full HTTP acceptance remains B11-2, actual environment E3 clearance and final ACL remain mandatory before release. Next I08 after CI confirmation.

I07 switch confirmed: a7f3631 both CI green (Foundation 46228153236, Dedicated 46228153105). Active head 0025 verified in clean DB and dedicated migration CI; historical regressions retained. Main I07 complete; operational E3 and target HTTP acceptance I11 remain open. I08 started: external custody actor lock/recheck, active CO location, active writeoff conflict on external dispatch, outstanding manifest receipt check, return wording consistent with unchanged CO balance. Existing three-type HTTP regression updated. CI pending. Next writeoff request workflow, restoration and correction. No new roles or schema.

I08 writeoff request foundation: 0f08764 both CI green (Foundation 46230351439, Dedicated 46230351434). Add transactional submit/start/cancel service on existing card_writeoff_requests, mandatory initiation code and cancellation reason, role and state guards, actor snapshot events, duplicate/conflict checks and regression test. No card state or location changes. Conservative initiation scope CO/archive, available unpacked cards only; exact eligibility and rejection reason catalog remain to reconcile before UI/execution. Explicit execution permission, rejection, execution, restoration, correction and UI remain open. CI pending.

I08 writeoff execution: 5eba769 both CI green (Foundation 46231518285, Dedicated 46231518276). Add revision 0026_card_writeoff after 0025 for written_off and explicit card_writeoff_execute, reuse audited admin permission service, add archive reject and execute with locked grant, request/card rechecks and append-only events. No physical deletion or relocation. Minimal technical refusal codes basis_not_confirmed/operation_conflict; admin grant management follows existing permission mechanism (implementation choices). Target execution regression added and CI target revision assertions updated; prior regression suite retained. CI pending. UI, restoration, correction and full integration remain open.

I08 writeoff UI: 4beb9f3 both CI green (Foundation 46232020339, Dedicated 46232020329). Connect CO/archive request register, CO patient-name selection and submission, role/state actions and refusal reason selection, historical actor snapshot display, and admin execution-grant form. Add target HTTP regression to the existing target CI step. No new schema or roles. CI pending; restoration, correction and final I08 checks remain open; eligibility/retry and movement conflict integration remain tracked.

I08 direct card restoration: ecf2033 both CI green (Foundation 46232567865, Dedicated 46232567845). Implement active admin P07 restoration from written_off to active with mandatory reason, original completed writeoff event reference, atomic DomainEvent and AdminSecurityAudit, unchanged location/custody and original request. Add admin search/form and extend target execution regression with restoration and denied/repeated calls. No new schema or roles. CI pending; card correction and existing I08 residual integration checks remain open.

I08 card correction: c05819e both CI green (Foundation 46233080475, Dedicated 46233080528). Implement explicit card_correct service using existing grants and current search scope, actor/grant/card locks, mandatory reason, old/new name/DOB and actor snapshot event. Number/phone/location/status remain unchanged. Link form from authorized search results and add integration regression. Also label written_off cards in search. No new roles or migrations. CI pending; remaining I08 eligibility/retry/movement integration and final checks remain open.

I08 final movement integration: 4159e97 both CI green (Foundation 46233542059, Dedicated 46233542044). Block ordinary packing/standalone handover and grouped reservation creation for active writeoff requests under the existing card lock; align submission placement guard with execution; target regression checks denial and release on cancellation. No schema or roles added. CI pending. Remaining eligibility and non-machine-verifiable retry basis are tracked rather than introducing new product workflow; I08 not closed until CI confirmed.

I08 main implementation accepted: fa08426 both CI green (Foundation 46234035835, Dedicated 46234035857). Residual eligibility/retry verification retained in B08-1 before release, not marked closed. I09 started: target role homes separate from management analytics; active admin or explicit dashboard_view for active CO/archive, branch denied; current queues from target receipt and placement facts, no patient data in management aggregates. Admin home remains administrative; legacy regression path unchanged. Organization-level aggregate scope for granted analytics is an implementation choice, does not grant object access. Historical series, filtered drilldowns, storage and history remain I09. CI pending.

I09 CI correction: 5860c99 Dedicated 46234544500 success; Foundation 46234544482 failed in Chromium responsive admin page at 768px (document width 835px; 745 passed, 1 failed, 56 skipped). Move analytics link from crowded header into existing responsive admin module grid. Existing browser assertion retained; no workflow or role changes. CI pending; target analytics tests and historical series remain next.

I09 historical movement: 33103e1 both CI green (Foundation 46234967346, Dedicated 46234967354). Add 7/30-day historical movement series from effective manifest timestamps (received boxes, P09 handed-over cards, P09 received cards), independent current queues, route filter, daily/7-day buckets and separate units. UTC calendar boundaries and effective rather than gross receipt counts are explicit technical defaults pending organization timezone/correction policy. Target HTTP access/role/invalid filter regression added to committed-schema CI. CI pending. Storage registry/map, filtered drilldowns and history remain open.

I09 CI correction: 46873ea Dedicated 46235458472 success; Foundation 46235458477 failed only in target analytics HTTP regression (3 passed, 1 failed): permission grant invalidates session_version as designed, but test minted token from stale fixture user. Refresh fixture after grant/revoke and assert old token rejected (401), new token authorized or denied (200/403). Production authorization unchanged. CI pending; storage registry/map next.

I09 storage: c5d4a94 both CI green (Foundation 46235847425, Dedicated 46235847401). Add archive/admin read-only storage table and section/shelf visual grouping from one filtered current-box projection, current member counts, empty boxes, placement state, number/count sorting, box detail with independent archive-location guard and cycle history. Table paginated 50, summary over entire filtered projection; no capacity estimates. Add HTTP role coverage and projection regression. No schema changes. CI pending; context history, remaining drilldowns and final UX checks open.

I09 context history: 2a0d534 both CI green (Foundation 46236383661, Dedicated 46236383664). Target /history becomes object selection rather than global feed; card and box context history with current object scope, branch events restricted to own branch authors, historical actor snapshot and correction reason/old-new fields; existing shipment detail timeline retained. Search and storage links added, target HTTP regression added. Legacy history kept until I10. CI pending. Remaining filtered analytics drilldowns, full prototype/browser parity and historical actor snapshots for older events remain tracked. No new schema or roles.

I09 final integration: 0aa333a both CI green (Foundation 46236875272, Dedicated 46236875259). Add management queue drilldowns from analytics tiles, preserving period/route, read-only identifiers without patient PII, 50-row pagination and target summary/detail equality regression. Access uses existing analytics authorization, not operational object access. CI pending. Historical series drilldown, full prototype parity and browser acceptance remain tracked in B09-1/I11; no new schema or roles. After CI, main I09 ready for I10.

I09 main implementation accepted: 4dddb1b both CI green (Foundation 46237368265, Dedicated 46237368224); historical graph drilldowns and full UX/browser acceptance retained before release. I10 phase 1: PostgreSQL default config and fail-fast URL validation, reject SQLite outside explicit isolated test mode, no SQLite database instance in PostgreSQL dependency initialization. Legacy regression fixture opts into test-only mode; default/production config and route boundary tests updated; README updated. CI pending. Legacy modules/auth branch, test-only adapter, dependency retirement, target writer/ACL integration remain I10. No operational database touched.

I10 runtime dependency isolation: ccb789a both CI green (Foundation 46237901041, Dedicated 46237901094). Move aiosqlite from application dependencies to dev-only, lazy-load SQLite adapter only in explicitly selected isolated test mode, remove unused eager auth/main imports. Add clean-process import regression with SQLite driver deliberately unavailable and no legacy router/adapter imports. Existing regression suite retained. CI pending. Physical deletion of legacy modules/test mode and target protected writers/ACL remain open. No operational DB changes.

I10 physical SQLite retirement: f40fe47 both CI green (46238370323/46238370322). Remove legacy SQLite adapters, routes, services, cleanup script and obsolete SQLite-only test modules (55 files); preserve mixed auth PostgreSQL tests, shared UI checks, domain tests and all PostgreSQL tests. Main/config/dependencies/auth now PostgreSQL-only even in test mode; remove aiosqlite from dev dependencies. Existing Git history preserves retired tests. CI pending. PostgreSQL old-schema compatibility paths, protected commands/runtime ACL and final coverage remain open; no working database modified.

I10 CI correction: f1550d8 both workflows failed at test collection (Foundation 46239034709, Dedicated 46239034678): mandatory I01 environment restoration test still imported removed SQLite fixture. Replace its SQLite fixture dependency with isolated PostgreSQL configuration context; preserve test name, both cases and mandatory report gate. No application or database change. Repeat CI pending.

I10 CI correction: f57ac3d Dedicated 46239231363 success; Foundation 46239231357 failed at setup of the retained PostgreSQL throttle test because its former class-method self parameter remained after SQLite test retirement. Remove self and explicitly mark async test. All other collected cases reached completion; no runtime code or test assertions changed. Repeat CI pending. Legacy PostgreSQL paths and protected commands/ACL remain open.

I10 target storage retirement: a9f195e both CI green (Foundation 46239464671, Dedicated 46239464667), physical SQLite retirement confirmed. Disable individual card shelf placement/removal on committed target schema at route and service boundaries; hide corresponding controls and retain box packing. Add target HTTP regression; pre-cutover rehearsal paths preserved only for existing schema tests pending I10 cleanup. No destructive migration or data deletion. CI pending.

I10 protected commands first slice: 128bff6 both CI green (46239757980/46239758013). Migration 0027 adds SECURITY DEFINER singleton location bootstrap with fixed search_path, schema-qualified writes, no PUBLIC EXECUTE, runtime explicit grant when provisioned. Target startup calls protected function; old-schema rehearsal path retained. Target CI tests restricted runtime execution without direct location INSERT and idempotence; target head assertion updated. Global runtime DML revocation not activated because other writers remain. CI pending.

I10 CI correction: 13d3796 Foundation 46240047966 success (including restricted bootstrap test); Dedicated 46240048011 failed only at committed E4 schema assertion pinned to 0026 after successful upgrade to 0027. Update expected target revision to 0027, retain existing cutover assertions. No runtime code change. Repeat CI pending; remaining protected commands and ACL open.

I10 protected permission command: df66ac0 both CI green (46240294629/46240294647). Migration 0028 moves grant/revoke of existing explicit permissions into SECURITY DEFINER command, fixed search_path, no PUBLIC execute, runtime allowlist; validates actor and target, serializes with existing admin lock, records audit and revokes sessions atomically; repeated same-state requests are no-op. Target service calls command, old-schema rehearsal remains. Restricted runtime regression for deny/grant/revoke/audit/session generation, both CI revision assertions updated. CI pending. General command ledger, other writers and final ACL remain open.

I10 protected card correction: ac0cc57 both CI green (46240572874/46240572860). Migration 0029 adds restricted SECURITY DEFINER correction of name/DOB, with actor grant and scope checks, row locks, atomic event with before/after/reason, fixed search_path and no PUBLIC EXECUTE. Target service invokes command; target tests cover denied scope/grant, success, unchanged and restricted runtime without direct card DML. Both CI revision checks updated. CI pending. Other writers, command ledger and final ACL remain open.

I10 CI fix: 982a2e4 Dedicated 46240894464 success; Foundation 46240894478 target correction tests failed because legacy card triggers resolve unqualified public relations under protected command search_path. Keep fixed pg_catalog, public, pg_temp (trusted public; explicitly revoke and verify runtime CREATE, no PUBLIC CREATE). Test role switch uses nested transaction so SQL failures are not masked by RESET ROLE. Migration 0029 not released; corrected in place. Repeat CI pending. Remaining protected writers and ACL open.

I10 protected external custody: ce21908 both CI green (46241199019/46241199045). Migration 0030 adds restricted mark/return command preserving CO balance, existing role/reservation/writeoff/packing/shipment checks and atomic history. Target service uses SQL command; old-schema rehearsals retain prior implementation. Target regression covers all three external states, denied actor, repeated transitions and restricted runtime without card DML. Both head assertions updated. CI pending. Other writers, ledger and final ACL remain open.

I10 protected intake: ab38d7b both CI green (46241514651/46241514608). Migration 0031 moves QR/manual card creation and event into restricted command, verifies branch scope, unique number, matching QR reuse and manual confirmation, serializes by location/number. Existing manual preview retained; protected QR and SQL manual regression added. Packing and final read-only preview/ACL integration remain open. Both CI revision assertions updated. CI pending.

I10 protected ordinary packing: fea08e1 both CI green (46241829207/46241829111). Migration 0032 adds restricted create/add/remove box packing command, scope and conflict checks, cycle close/reopen, append-only events. Existing grouped-request-specific paths remain until P09 conversion; old schema rehearsals retained. Restricted runtime round-trip test added; both CI revision checks updated. CI pending. Repack/P09, box writeoff, shipment, admin, ledger and final ACL remain open.

I10 CI correction: 6f83a02 Dedicated 46242167252 success; Foundation 46242167246 failed 10 pre-cutover rehearsal cases (433 passed, 67 skipped). The rehearsal temporarily installs target manifest triggers without applying migration 0032; the protected packing gate incorrectly rejected this schema. Allow legacy packing only at the existing pre-cutover revision, retain fail-closed committed target behavior. Reject NULL packing action explicitly. Repeat CI pending. No new scope.

I10 ordinary shipment draft lifecycle: 0427c25 both CI green (46242510190/46242510163). Migration 0033 protects draft create, manifest add/edit and cancel, validates author/scope/routes/courier/box contents and preserves events. Restricted runtime test added; both CI head assertions updated. Handover/receipt, P09 and final ACL remain open. CI pending.

I10 ordinary shipment transport: e3c5ad7 both CI green (46242849539/46242849533). Migration 0034 adds protected handover, individual and bulk box receipt and conditional closure, preserving box-only manifest and events. Service integration and restricted runtime transport regression added; both CI head assertions updated. CI pending. Discrepancy operations, P09, remaining writers, ledger and final ACL remain open.

I10 CI correction: b9cc005 Dedicated 46243535522 success; Foundation 46243535501 failed in target transport test (18 passed, 1 failed), PL/pgSQL variable boxes conflicted with relation name. Rename local array to selected_box_ids; no business logic or test changes. Repeat CI pending.

I10 shipment discrepancy/history commands: 922febf both CI green (46243813903/46243813932). Migration 0035 protects record/resolve discrepancies, conditional closure, receipt correction fact and reconfirmation without implicit physical reversal. Service integration and restricted runtime regression; both CI head assertions updated. CI pending. B05-1 effective invalidation/reopening remains open; P09 and other writers, ledger and final ACL remain open.

I10 P09 protected draft lifecycle: 9726be2 both CI green (46244120022/46244120020). Migration 0036 protects grouped request create/edit/submit, preserves reservation checks and historical item events. Target service integration and restricted runtime regression added; both CI head assertions updated. CI pending. P09 processing, fulfillment, cancellation, remaining writers, ledger and final ACL remain open.

I10 P09 protected processing: 3838fed both CI green (46244511163/46244511140). Migration 0037 protects all-position extraction, removal/return, result correction, not_found and no-shipment completion. Internal reservation-aware packing function is not executable by runtime; service integration and restricted runtime regression added. Both CI head assertions updated. CI pending. P09 fulfillment/cancellation, remaining writers, ledger and final ACL remain open.

I10 P09 protected fulfillment: b1aadc8 both CI green (46244830499/46244830423). Migration 0038 protects complete card-only manifest creation, courier reassignment, handover, individual/bulk receipt and final parent closure. Service integration and restricted runtime regression added; both CI head assertions updated. CI pending. P09 cancellation, remaining writers, ledger and final ACL remain open.

I10 P09 protected cancellation: 8f22719 both CI green (46245138796/46245138628). Migration 0039 protects cancellation before handover, author/archive permission and reason checks, draft shipment cancellation, return of extracted cards and release of reservations. Service integration and restricted runtime regression added; both CI head assertions updated. CI pending. Remaining non-P09 writers, ledger and final ACL remain open.

I10 protected storage: 860658b both CI green (46245453278/46245453236), P09 main command conversion confirmed. Migration 0040 protects ordinary shelf placement, movement, batch placement/movement and empty-box removal with reservation checks and history. Service integration and restricted runtime regression added; both CI head assertions updated. CI pending. B06-1/B06-2 and remaining writers, ledger and final ACL remain open.

I10 protected writeoff: 6c24da4 both CI green (46245754777/46245754735). Migration 0041 protects submission, processing, cancellation, rejection, execution and restoration with existing permissions, conflict checks and audit facts. Restricted runtime regression added; both CI head assertions updated. CI pending. B08-1 refusal-basis remainder and other writers, ledger and final ACL remain open.

I10 protected administrative directories: 4002e4e both CI green (46246197929/46246197923). Migration 0042 protects branch/location, courier and shelf create/update/activation with admin authorization and audit. Restricted runtime regression added; CI head assertions updated. CI pending. User account mutations, remaining writers, ledger and final ACL remain open.

I10 protected user administration: b6fe614 both CI green (46259166717/46259166697). Migration 0043 protects user creation/update, roles, branch validation, activation/deactivation, session invalidation and audit; existing application reauthentication contract retained. Restricted runtime regression added; CI head assertions updated. CI pending. Credential reset, auth writes, other mandatory writers, ledger and final ACL remain open.

I10 protected authentication writes: 014b721 both CI green (46259498777/46259498793). Migration 0044 protects credential reset/change, authentication audit and throttle writes, preserving application password verification and existing throttle policy. Restricted runtime regression added; CI head assertions updated. CI pending. Remaining writers, ledger and final ACL remain open; application row-lock paths still require reconciliation before ACL cutover.

I10 0044 CI correction: 8193e44 dedicated CI green (46261013930), Foundation failed (46261014134) in three historical unit tests: session mocks did not define the new command-availability probe. Explicitly model pre-cutover schema in these tests; assertions and production logic unchanged. Target-schema regressions were skipped by failed historical suite. CI rerun pending.

I10: 806b134 confirmed green in Foundation 46261987845 and Dedicated 46261987836. Authentication regression corrections verified. B05-1 remains open: effective invalidation and reopening implementation not committed. No scope expansion.

I10 B05-1: migration 0045 adds explicit invalidation, ordinary reopening and effective closure checks; regression extended. CI and UI verification pending; B05-1 remains open.

I10 B05-1 CI correction: 48eb9c1 Dedicated 46264708465 success, Foundation 46264708494 failed in target receipt correction at ck_shipment_received_fields. Preserve prior closing metadata in append-only reopening event, clear current header on reopening and set new metadata on reclosure; use actual clock for correction/reconfirmation, show invalidated receipt in timeline. Extended regression; repeat CI pending. B05-1 remains open.

I10 B05-1: 42d3697 both CI successful (Foundation 46265053446, Dedicated 46265053481). Effective invalidation/reopening and reclosure regression verified; timeline updated. Full browser verification remains outstanding under existing I11 UX gate. Proceed to B06-1.

I10 B06-1: migration 0046 implements protected single-box placement correction during active reservation, explicit archive-only placement_correct grant via existing admin permission mechanism, closed reason catalog wrong_shelf/unrecorded_move, separate event and UI form. Initial rejection regression added; positive reservation-path test and CI verification remain open. No new role or route between locations.

I10 B06-1: 6884126 both CI successful (Foundation 46265744452, Dedicated 46265744388). Added positive restricted-runtime integration test for correction during submitted P09 reservation, normal move refusal, retained placement history, unchanged request, membership and location. Positive test CI pending.

I10 B06-1: 557b53e both CI successful (Foundation 46266003646, Dedicated 46266003700); positive reservation correction verified. B06-2: new target option in existing single-source regroup form, create and transfer in one savepoint via protected packing commands; source placement retained. Atomic rollback/positive regression added. CI pending; final browser and runtime ACL gates remain.

I10 B06-2: ee9a826 both CI successful (Foundation 46266288750, Dedicated 46266288600). New-target regroup and rollback verified. B06-5: migration 0047 prohibits direct individual card placement INSERT/UPDATE/DELETE, preserves historical rows/read compatibility, extends target regression. Existing target service/HTTP/UI retirement retained. CI pending; populated historical data reconciliation and schema cleanup remain pre-release I11 gates, no destructive deletion.

I10 B06-5: e6dc7f0 both CI successful (Foundation 46266531360, Dedicated 46266531335); individual placement writes retired, historical schema review remains I11. B08-1: 0048 requires explicit CO confirmation of resolved previous rejection before resubmission; persists previous request reference and confirmation in immutable submission event. Existing eligibility checks remain; UI shows refusal and requires confirmation; search excludes legacy shelf placements. No new workflow; archive reviews new request normally. Regression updated; CI pending.

I10 B08-1: f7625b0 both CI successful (Foundation 46266827467, Dedicated 46266827459). B10-1: migration 0049 adds protected empty-box writeoff, private command ledger with versioned successful result, actor/input binding, serialized replay and current scope checks for this command. Restricted-runtime regression added. This is first ledger integration only; other command families, stable HTTP key propagation, event envelope and final ACL still open. CI pending.

I10 B10-1: 2d99cb9 both CI successful (Foundation 46267254590, Dedicated 46267254615). Migration 0050 connects P09 draft create/edit/submit to command ledger with stable form command UUID, input hash, current CO/owner check and exact successful replay; old draft SQL entrypoint runtime EXECUTE revoked. Regression added; CI pending. Other command families and final ACL remain open.

I10 B10-1: f302dd3 both CI successful (Foundation 46267588502, Dedicated 46267588577). Correct central template command_key context; migration 0051 connects P09 archive processing/start/remove/restore/not_found to ledger, stable form keys and revocation of prior runtime SQL entrypoint. Replay regression added; CI pending. Fulfillment, cancellation, remaining command families, event metadata and final ACL remain open.

I10 B10-1 CI correction: b4431a7 both workflows failed during target migration 0051 (Foundation 46268053064, Dedicated 46268053438). Missing uuid in REVOKE EXECUTE signature; align with existing 0037 function signature. No business logic changes. Repeat CI pending; P09 fulfillment/cancellation ledger and final ACL remain open.

I10 B10-1: 41a361b both CI successful (Foundation 46268301042, Dedicated 46268301079). Migration 0052 connects remaining P09 fulfillment and cancellation operations to ledger and stable form keys; revoke previous runtime entrypoints. CI pending; other command families and final ACL remain open.

I10 B10-1: f9b64eb both CI successful (Foundation 46268616761, Dedicated 46268616767). Migration 0053 connects ordinary shipment draft, handover, receipt and discrepancy families to command ledger and revokes prior runtime entrypoints; service accepts optional command UUID; handover replay regression. Stable keys in ordinary shipment HTTP forms still pending. CI pending; remaining command families and final ACL open.

I10 B10-1: 3bb0b75 both CI successful (Foundation 46268945226, Dedicated 46268945251). Ordinary transfer/draft/receipt/discrepancy forms now pass stable UUIDs; compound transfer uses deterministic create/manifest/handover keys and existing protected edit command in one transaction. Historical rehearsal retained. CI pending. Remaining command families and ACL open; compound draft vs dispatch intent and end-to-end replay verification remain tracked.

I10 B10-1: 9a9289c both CI successful (Foundation 46269277691, Dedicated 46269277728). Migration 0054 connects ordinary packing and storage command families to ledger, revokes old runtime entrypoints, adds packing replay regression. HTTP keys, special placement correction, protected regroup, remaining command families and final ACL still open. CI pending.

I10 B10-1: 2b7ded3 both CI successful (Foundation 46269582060, Dedicated 46269582036). Stable form keys now wired to ordinary packing, box writeoff and archive placement/movement/removal including batch operations. QR/manual intake itself, compound intake replay, special correction, protected regroup and final ACL remain open; CI pending.

I10 B10-1: ea3dc6a both CI successful (Foundation 46269961197, Dedicated 46269961203). Migration 0055 moves archive regroup (existing/new target) into atomic protected command with ledger and connects placement correction to ledger; stable form keys and restricted runtime regroup replay regression. CI pending. Remaining card/admin families, event metadata, legacy write paths and final ACL remain open. No new workflows.

I10 B10-1: 9cac52d both CI successful (Foundation 46270394005, Dedicated 46270393989). Migration 0056 connects card registration, correction, custody and writeoff/restore to ledger; services accept optional command UUIDs. Manual registration preview avoids direct write locks on target schema. Old runtime SQL entrypoints revoked. CI pending; stable card HTTP keys, admin commands, event metadata and final ACL remain open.

I10 B10-1 CI correction: 3c46e1a Dedicated 46271161536 passed; Foundation 46271161576 failed in two tests calling retired SQL entrypoints. Tests now exercise new ledger entrypoints, exact replay and revoked EXECUTE; historical schema checks retained. Repeat CI pending. Fixed remaining scope: (1) card/admin commands including HTTP keys, (2) legacy write retirement, (3) final ACL and CI. No new business requirements.

I10 B10-1: fe16731 both CI successful (Foundation 46271516728, Dedicated 46271516159). Stable form command keys wired to standalone registration, packing registration (derived child key), external custody, writeoff and restoration. Card correction route and admin commands remain in fixed block 1; legacy retirement and ACL are blocks 2–3. CI pending.

I10 B10-1: 3141403 both CI successful (46272327399, 46272327363). Migration 0057 connects administrative directory, user and permission operations to ledger, revokes old runtime entrypoints. CI pending; stable admin form keys and credential operations remain in block 1. Fixed scope unchanged.

I10 B10-1 CI correction: 438c69c Foundation failed at committed target schema regression (46272867262); permission test switched to 0057 ledger interface, retains historical interface, verifies revoked legacy EXECUTE and same-key replay (ea7bda6). Repeat CI pending. Fixed scope unchanged.

I10 B10-1: Administrative directory/user/permission form keys and card correction form key wired (cf5eeba, 8e4b621); credential operations and final legacy/ACL gates remain; CI not yet confirmed.

I10 B10-1: Target credential reset/change, authentication audit and throttling now fail closed if protected commands are absent (77ea0ae, 90f8d1b); historical regression fallback retained. CI pending; credential ledger contract and final legacy/ACL gates not closed.

I10 B10-1: Owner confirmed all CI green through a8bcbbc; automated push-run lookup unavailable. Migration 0058 adds runtime table DML revocation, read grants excluding private ledger and migration version, and dedicated CI ACL assertion (28d8437, 20542dc, 0b0c12b). New CI pending; credential ledger and runtime workflow compatibility not yet verified.

I10 B10-1: 0059 connects existing password change/reset command to ledger (b882d1a, 465d34c), restricted runtime regression covers replay, changed input and revoked legacy EXECUTE (e3754d2); both CI revision assertions updated (6192832, 1457d07). Credential command IDs generated server-side; HTTP replay not verified. Final CI and runtime compatibility pending; fixed scope unchanged.

I10 B10-1: 238becd both CI successful (Foundation #1954 / 46276421494, Dedicated #340 / 46276421473). 0058 and 0059 confirmed; intermediate revision assertion failures superseded. Password change/reset HTML forms now propagate command UUID to existing credential ledger; repeated reset with regenerated hash is rejected rather than returning a different temporary password; no plaintext password persisted. CI pending. Final restricted-runtime workflow compatibility remains to be verified.

I10 B10-1: d1e9ae6 both CI successful (Foundation #1955 / 46277114450; Dedicated #341 / 46277114454). Final runtime compatibility review identified direct SELECT FOR UPDATE in credential HTTP paths and card correction GET; runtime has no UPDATE privilege. Removed redundant credential row locks (existing transaction advisory lock and protected SQL mutation checks retained); card correction inspection now read-only while historical mutation retains locks. Restricted runtime inspection regression added. CI pending; no scope expansion.

## I10 closure and I11 start

875e9f3 both CI successful (Foundation #1956 / 46277507749; Dedicated #342 / 46277507720). B10-1 implementation closed: PostgreSQL-only, protected command families and form keys, legacy runtime writes denied, final ACL and compatibility fixes verified by existing CI. Historical migration fixtures retained. I10 complete in isolated target environment; external database, browser/HID, full HTTP and deployment acceptance remain in existing I11 backlog. No production authorization.

I11 B11-2: added grouped P09 HTTP lifecycle test with three synthetic cards, actual role-authenticated routes, restricted runtime identity, draft/submit/start/full handover, individual then bulk receipt, completed parent and released reserves. Included in target Foundation CI. Test not yet executed; CI pending.

B11-2: be8b51f Dedicated #343 passed; Foundation #1957 failed only grouped HTTP test (35 passed, 1 failed): Jinja entry.items resolved to dict method in archive queue. Use explicit item key in template; no business logic changes. Repeat CI pending.

I11 B11-2 CLOSED: 6f8c221 Foundation #1958 (46278190499) and Dedicated #344 (46278190678) successful; target suite 36 passed including P09 HTTP lifecycle, historical suite 443 passed / 86 skipped. I11 B11-1: existing Chromium workspace test adapted to active four-role target schema and grouped P09/writeoff routes; added dedicated target-schema browser CI step. No product changes. CI pending. Hardware HID, full release acceptance and actual DB remain open.

I11: e46bc1c both CI green (Foundation #1959 / 46278524165; Dedicated #345 / 46278524172). Target four-role Chromium workspace check passed. QR/HID: focused QR field and Enter submission added to both branch workflows; Chromium keyboard-input regression covers registration, duplicate, packing and invalid QR. CI pending. Physical scanner acceptance remains external. Fixed seven items unchanged.

I11 QR/HID: 2e884bc Dedicated #346 passed (46278869167); Foundation #1960 (46278869172) target server suite 36 passed, browser QR test failed only at invalid payload because base and child templates rendered duplicate error alerts. Successful registration, duplicate and packing assertions passed. Remove redundant child alerts in both QR pages, retain shared base alert and full test. Repeat CI pending; physical HID remains unverified.

I11 fixed scope: #1961 (46279218279) and #347 (46279218265) green at f3b14a4. Final automated regression: historical 443 passed/87 skipped; target 36 passed; Chromium 2 passed; dedicated 19+25+35 passed. Historical skips are assigned to target-schema or dedicated-fixture suites by their test files; those suites passed without reported skips. Total 560 successful pytest executions, not unique cases. Point 3 software QR/HID passed; physical scanner acceptance remains unverified. Point 4 automated comprehensive checks complete on isolated CI; actual environment and retained-data validation are point 5, final restore point 6 and deployment point 7. No production access or release authorization. Proceed to point 5 without adding tasks.

I11 point 5: 2a3f009 both CI green (Foundation #1962 / 46279858142; Dedicated #348 / 46279858112). Existing E3 read-only reconciliation and 0025 transactional gate reused. Added I11-DATABASE-PREFLIGHT.md with operator read-only snapshot command, version-specific gate and safe output. Actual database connection not available; no live inspection or migration executed. Point 5 remains open; fixed seven-item scope unchanged.

I11 point 5: ab7141b both CI green (#1963/#349); engineering preparation complete, actual read-only inventory/E3 and migration remain release gates, no live access. Continue point 6 independently: extend existing dedicated encrypted restore CI to compare all public table counts and deny restored runtime direct DML/ledger SELECT. No claim of reconstructed full runtime ACL or actual production backup; CI pending. Seven items unchanged.

I11 point 5 CLOSED / retained-data work not applicable: owner confirmed 2026-11-29 that service has never been deployed and no existing database or retained data exists. First deployment uses clean PostgreSQL 16 and Alembic upgrade head 0059_credential_ledger with dedicated principals; clean migration already verified by both CI at dd3372e (Foundation #1964 / 46280666547; Dedicated #350 / 46280666521). B00-1 existing database inventory and B02-1 actual E3 clearance no longer release blockers. Synthetic upgrade/restore regressions retained; actual installation remains point 7. Point 6 extended restore count and negative ACL checks passed; full runtime ACL reconstruction and command smoke after restore remain to verify. No scope expansion.

I11 point 6: 436ac3a both CI green (#1965/#351). Extend existing isolated restore rehearsal only: recover source effective runtime table SELECT and function EXECUTE grants, compare source/restored privilege lists, verify runtime read and existing DML/ledger denials. No new business features. Repeat CI pending; production installation remains point 7.

I11 point 6 software CLOSED: 560b565 Foundation #1966 (46281284078), Dedicated #352 (46281284074) successful; encrypted restore, all table counts and tested runtime SELECT/EXECUTE ACL parity and denials passed. Point 7 started: greenfield installation instructions, explicit timer activation and loopback service behind TLS. No live deployment or physical HID performed. CI pending. Fixed scope unchanged.

I11 point 7 software preparation complete: 7224b75 Foundation #1967 (46281662970) and Dedicated #353 (46281662933) successful. Fixed seven-item implementation scope complete in isolated CI; actual installation, physical HID, operational backup and site acceptance remain unperformed. No production deployment or authorization claimed. Existing backlog acceptance gaps are not silently closed.

Final backlog reconciliation 2026-11-29: 9a2d126 Foundation #1968 / 46281979040 and Dedicated #354 / 46281979212 green. Updated stale statuses using confirmed I10/I11 evidence; retained explicit per-operation browser/concurrency, historical analytics and rollback coverage limitations plus first-site deployment/HID/backup acceptance. Existing-data reconciliation not applicable. No additional tasks or source changes; stop before first local deployment per owner.

### 2026-11-30 — B09-1 / B11-1, ветка feature/ux-frontend-redesign

- Базовый коммит f933f3b, проверены Git blob SHA всех пяти UX-08. Общая оболочка использует шапку, панели, размеры колонок и токены согласованного дизайна.
- V8: список доступных коробок с переходом к составу, отметки коробок при формировании черновика, QR и ручная регистрация, реестр с фильтром даты создания. UX-09.4C оставляет открытой семантику общего отказа при пакетном формировании нескольких черновиков. Действующий обработчик сохраняет одну курьерскую группу за операцию.
- V11: четыре показателя главной, раскрываемые карточки заявки, получения и коробки ЦО. P09 и полномочия остаются в существующих обработчиках. Визуальное сравнение состояний внешнего хранения, списания и всех этапов отправки ещё требуется.
- V14: главная, раскрываемые отправления и заявки, переключение вида хранения, хронология объекта и реестры. Исторический период в реестре архива действует на завершённые отправления. Состояния расхождений, размещения и перегруппировки требуют отдельного сравнения на заполненной базе.
- V6: главная с плитками, реестр пользователей и раскрываемая карточка сотрудника. Остальные справочники, аудит и корректировки используют общую оболочку, их детальные состояния ещё требуют визуальной приёмки.
- V5: плитки текущих очередей, итоги и графики с реальными данными, общая шкала для передачи и получения карт. Детализация исторических графиков остаётся открытой. В прототипе раздел хранения виден внутри аналитики. Действующий /storage разрешён архиву и администратору, поэтому право dashboard_view у ЦО не даёт перехода в этот реестр.
- Скриншоты сняты в Chromium с синтетическими учётными записями на PostgreSQL 16. Сравнивались пять стартовых экранов, размеры, шапка, панели и мобильная компоновка. Совпадение всех внутренних рабочих состояний не подтверждено. B09-1 и B11-1 остаются открыты.
- Локальные проверки: PostgreSQL 16.16, Alembic до 0059_credential_ledger. Исторический набор на чистой базе: 443 passed, 88 skipped. Целевой серверный набор: 36 passed. Целевой Chromium: 3 passed, включая QR-ввод с клавиатуры, повторный скан, неверный QR и повторное открытие коробки из списка. Ветка добавлена в условия запуска обоих CI workflows; удалённый CI на ней ещё не запускался.

### 2026-11-30 — функциональная навигация после локальной приёмки 9e038e99, PR №2

- Главное меню каждой рабочей роли задано по утверждённым прототипам. Серверные списки доступных маршрутов не участвуют в его построении. Филиал после входа на целевой схеме открывает коробки, а распределение, черновики и реестр находятся внутри «Отправлений».
- ЦО: внешний учёт, списание и история доступны из «Карты ЦО». Комплектование и распределение находятся внутри «Отправка коробок». Текущие и завершённые заявки разделены.
- Архив: размещение, перегруппировка, поиск и история доступны из «Хранения». Отдельно открываются загрузка по секциям и полкам, исходящие отправления и завершённая приёмка. Раздел «Заявки ЦО» содержит текущие и завершённые заявки и переход к списанию.
- Администратор: семь пунктов V6, восстановление и история доступны из поиска объектов. Аналитика сохраняет проверку dashboard_view, переход от итогов к графикам и навигацию «Аналитика движения / Хранение» для ролей с существующим доступом к хранилищу.
- Открыто: подготовка нескольких курьерских групп одним действием до проведения серверной команды, полная переработка рабочих карточек и сверка всех заполненных и исключительных состояний с V8/V11/V14/V6/V5. Права на хранилище для ЦО остаются прежними. B09-1 и B11-1 остаются открыты.
- Локальная проверка: 4 Chromium-теста, 6 целевых HTTP/серверных тестов и 4 исторических HTTP-теста прошли на PostgreSQL 16. Браузерный сценарий охватил QR, формирование черновика, передачу курьеру, приёмку архивом и отправку групповой заявки ЦО. Исправлен сбой отображения состава сохранённого черновика заявки. Сняты стартовые и заполненные состояния всех пяти рабочих интерфейсов.
- ЦО: карточка заявки открывается из реестра и автоматически после создания черновика. Поиск кандидатов и правка состава остаются внутри карточки; просмотр ограничен автором. Повторно прошли браузерный набор и защищённый HTTP-сценарий P09, дополненный открытием сохранённой карточки.

### 2026-11-30 — внутренние рабочие экраны UX-08, PR №2

- Исправлены устаревшие ожидания Foundation #1974/#1975. Поиск и история проверяются в соответствующих рабочих контекстах, манифест и редактирование проверяются в отдельных карточках. Проверки бизнес-операций и запрета доступа сохранены.
- V8: компактное однострочное поле QR с прежним форматом, раскрываемый поиск и ручное создание, состав коробки сразу под действиями. Сохранены отдельная регистрация и QR-этикетка. В отправлениях остаётся один курьер на черновик. UX-09.4C прямо оставляет открытой семантику пакетного отказа: общий откат либо независимые результаты групп.
- V11/V14: отдельные карточки заявок и получения. Приёмка архива показывает коробки, расхождения и хронологию, после приёмки доступен переход к размещению. Карточка коробки открывается отдельно от реестра хранения. Защищённые команды P09 и PostgreSQL ACL сохранены.
- V6: карточка сотрудника имеет четыре вкладки, формы используют прежние защищённые операции. V5: детализация очереди сохраняется при смене периода или маршрута, данные читаются из PostgreSQL. Дублирующие блоки быстрых действий убраны из ЦО и архива.
- Локальный полный набор на исторической схеме: 443 прошли, 89 пропущены. Целевой набор Foundation: 36 прошли. На целевой схеме Chromium: 4 прошли, сняты пары заполненных состояний пяти интерфейсов.
- На приёмке остаются сценарии нескольких курьерских групп, детальные состояния комплектования, размещения и перегруппировки, справочников, поиска объектов и исторических графиков. B09-1 и B11-1 открыты.

### 2026-11-30 — восемь оставшихся экранов UX-08, PR №2

- Филиал V8: распределение отдельных коробок и групп по курьерам, просмотр и очистка назначений, создание независимых черновиков одним действием. Все защищённые команды создания и резервирования работают в общей транзакции. Детерминированные ключи и корреляция привязывают повтор к исходному полному составу. Откат при ошибке второй группы проверен на черновиках, резервах, событиях и журнале команд. Передача каждого черновика проверена отдельно.
- Филиал V8: состав коробки представлен компактными строками. Видны имя, номер, дата рождения и индивидуальное удаление карты.
- ЦО V11: карточка заявки показывает таблицу карт с результатом архива и фактическим временем получения ЦО. Формы редактирования, отправки и отмены остаются в карточке. Серверные правила P09 сохранены.
- ЦО V11: открытие отдельной карточки комплектования, добавление существующих карт, выбор коробок флажками и переход к черновикам и реестру. Создание новых карт через комплектование ЦО недоступно.
- Архив V14: в карточке отправления каждая коробка имеет статус и контекстные действия, расхождения и хронология выделены отдельно. Для принятой коробки открывается её карточка хранения.
- Архив V14: размещение, перемещение и перегруппировка доступны в контексте выбранной коробки, сохранены общие операции и защищённые проверки склада.
- Администратор V6: формы изменения и активации филиала, курьера и полки вынесены в карточки. В поиске администратора можно открыть историю коробки по номеру или найти карту по точному номеру. Четыре вкладки сотрудника сохранены.
- Аналитика V5: раскрываемая таблица значений по периодам использует те же ряды PostgreSQL, что и графики и итоги.
- Проверки: полный локальный набор 443 прошли и 90 пропущены; целевой серверный набор Foundation 37 прошли. Визуальные сравнения собраны для восьми рабочих состояний на синтетических данных. Технические проверки не закрывают B09-1 и B11-1 до приёмки владельцем.

Branch V8 owner rejected prior partial parity; F-01/F-02: direct prototype-shaped packing list/count/writeoff, compact scanner, toggle panels, HTMX debounced lookup, two-column manual form and separate duplicate confirmation. Retain contextual standalone registration and print per approved operations. CI pending; reserved-box read-only state and unified shipment screen remain to implement, no other role changes. B09-1/B11-1 open.

Branch V8 F-03–F-05: 36ce951 green #1980/#1981/#361; unified transfer page distribution, group edit, drafts and date-filtered sent registry; existing protected commands unchanged. Legacy schema single-draft compatibility retained. CI pending. F-01 read-only reserved-box state and F-06 owner acceptance remain.

Branch V8 F-01/F-06: dc3a683 Foundation #1982/#1983 browser failure (couriers added in separate session after transfer page load; stale select options), Dedicated #362 green. Refresh test after directory creation. Reserved boxes visible within existing branch location scope, read-only composition, disabled writeoff/removal, no scanner/search/manual edit; mutation checks retained. Browser regression added. F-01–F-05 implementation complete pending CI and owner acceptance; no other roles changed.


### F-06 — замечания локальной приёмки филиала V8
Владелец выявил шесть дефектов: отсутствие сообщения при назначении курьера без коробок, отсутствие фактической блокировки коробки в черновике, несогласованный номер коробки, термин «Манифест», неверные подразделения маршрута, лишняя кнопка отдельной регистрации. Первым исправлением возвращено сообщение V8 и удалена лишняя кнопка; браузерные проверки обновлены. Остальные четыре дефекта открыты. CI и повторная локальная приёмка ожидаются. Прототип не изменён.

F-06: Foundation #1986/#1987 failed because HTTP test still required removed registration link; Dedicated #364 passed. Corrected outdated HTTP assertion, restored department names in shipment register/detail and composition heading, added explicit packing removal guard. Box numbering and actual lock acceptance remain open. CI pending.

F-06: Foundation #1988/#1989 and Dedicated #365 succeeded at 75af0730. D-17 requires a short readable unique number, V8 demonstrates BX-125, BX-126. Added PostgreSQL sequence and migration 0060 for new box display numbers BX-<integer>, retaining existing identifiers, protected packing ACL and ledger. Added protected packing numbering assertion. CI and local acceptance pending.

F-06: CI #1990/#1991/#366 failed after successful migration 0060 because two workflow assertions still required 0059_credential_ledger. Updated both exact revision assertions to 0060; no change to migration or security checks. CI pending.

F-06: CI #1992/#1993/#367 succeeded at ca80276. Owner local feedback: search/manual panels must be mutually exclusive; shipment register must use existing tabular register on /transfer, not separate cards/page. Reused shared register template, added status/period filters and historical composition counts, branch detail return link, browser regressions. CI and local acceptance pending.

F-06: CI #1994/#1995/#368 succeeded at aa0b023. Owner explicitly approved prototype-first implementation for all five workspaces: read complete approved HTML/CSS/JS, reproduce structure, design, interactions, validations, messages and focus behavior, connect existing protected server commands; consult business/technical documents for backend rules and later owner corrections only. Do not reinterpret UI, modify approved prototypes or expand scope. Compare application with reference, test concrete differences, verify CI and obtain local acceptance before next workspace. Branch V8: restored return-to-scan focus/reset, removal/cancel/handover confirmations, assignment feedback and exclusive draft editing. CI pending.

F-06: CI #1996/#1997/#369 succeeded at e75f8d03. Owner reported preliminary branch acceptance with a remaining filter alignment issue; scoped CSS correction aligns date labels, controls and buttons in the embedded register, with browser regression assertions. Owner directed archive V14 next after local verification; CO follows later. CI and final branch verification pending.

F-06: owner confirmed filter alignment locally and directed archive V14 next. Foundation #1998/#1999 failed only browser assertion requiring computed inline-flex on a flex item (CSS blockification yields flex); Dedicated #370 succeeded. Corrected assertion to accept both equivalent computed values, retaining center alignment and height checks. Started archive V14 from approved HTML/CSS/JS (unchanged blob 106c4626): home four task metrics, count incoming shipments rather than boxes, prototype wording and metric styling. Remaining archive screens and CI pending.

Archive V14 receipt: implemented prototype list, work/completed/all modes and date filters, receipt progress, detail actions and confirmations, discrepancy history. Missing-box clear-before-receive server change remains to be committed separately; do not treat receipt as complete until that change and CI. Branch acceptance CI #2000/#2001/#371 succeeded.

Archive V14: Foundation #2002/#2003 failed on obsolete incident page markup assertion; Dedicated #372 passed. Updated the assertion and terminology. Migration 0061 restores clear-before-receive and blocks receipt while missing mark is unresolved, preserving protected commands and history; updated CI target revision and browser scenario. CI pending.

Archive V14: Foundation #2004/#2005 failed because full logistics HTTP test still expected receipt before clearing missing mark; Dedicated #373 succeeded. Updated test to assert blocked receipt, clear marks, then receive. Started storage V14: operational /storage worklist defaults to unplaced and has three prototype tabs, box number/location/count and open/place action; occupancy report remains separate. Box detail and CI pending.

Archive V14: Foundation #2006/#2007 failed on expired SQLAlchemy test objects after rollback, Dedicated #374 passed. Refreshed shelf/actor fixtures after rejected operations. Storage detail now uses V14 header, collapsible composition table with birth dates, collapsible cycles and history link. Existing placement actions remain accessible; inline operations and full cycle membership timeline still pending. CI pending.

Archive V14: Foundation #2008/#2009 failed on protected discrepancy test expecting old order; Dedicated #375 succeeded. Updated runtime ACL test to assert receipt blocked until mark cleared. Box detail now has direct place/move dialog and remove confirmation returning to box; repack still links to existing focused operation. CI pending.

Archive V14: Foundation #2010/#2011 passed application/protected tests but failed obsolete browser navigation to placement page; Dedicated #376 passed. Browser now checks direct box dialogs. Added inline repack dialog, reservation-filtered cards, target/new box and cycle membership history. CI pending. Box history remains linked.

Archive V14: Foundation #2012/#2013 and Dedicated #377 passed at 2b941c1. Added inline box operation history; started grouped archive request V14 four tabs, list and detail layout, ready count and start/handover confirmations. Remaining request dialogs, printing, source history and no-ready behavior pending. CI pending.

Archive V14: CI 2014/2015/378 passed. Implemented item-result, draft and cancellation dialogs, printable register, request chronology and source box lookup. Explicit no-ready completion remains pending (protected process currently auto-completes); original shelf snapshot and shipment chronology still pending. CI pending.

Archive V14: CI #2016/#2017/#379 passed at cf1e008. Migration 0062 replaces automatic no-ready closure with explicit protected complete_empty command; UI confirmation and legacy path updated. Tests for old auto-close expectations still need alignment; new CI pending.

Archive V14: CI #2018/#2019 failed on two obsolete automatic-completion assertions, Dedicated #380 on old expected migration head. Updated both tests to verify processing before explicit completion and the dedicated head check. Added original shelf lookup at extraction and linked shipment history. New CI pending.

Archive V14: Foundation #2020/#2021 failed on the remaining runtime protected grouped processing test; Dedicated #381 passed. Updated test to verify explicit completion, permission rejection and idempotent replay. Implemented outgoing archive register tabs, seven-day dates for history/all and navigation to parent request. New CI pending.

Archive V14: Foundation #2022/#2023 failed because ORM Shipment lacks target-only request_id; Dedicated #382 passed. Replaced ORM access with target-schema checked SQL projection and preserved old-schema register. Implemented occupancy four metrics, expandable active section/shelf hierarchy and table with card-number/name search. CI pending.

Archive V14: Foundation #2024/#2025 and Dedicated #383 passed at 61a4cc9. Occupancy search now updates results automatically after 250 ms, retains focus and discards stale responses. Added browser regression for card number and empty results. Final CI and actual visual owner acceptance pending.

Archive V14: Foundation #2026/#2027 and Dedicated #384 passed at cb6e25f. Final source comparison removed duplicate legacy subnavigation from primary storage/grouped request screens and completed section card totals and expanded/collapsed labels. Visual acceptance by owner remains pending; no claim of pixel-level verification.

Archive V14: Foundation #2028/#2029 failed only on obsolete nested navigation assertion; Dedicated #385 passed. Browser navigation now checks actual V14 storage tabs, absence of the removed legacy link and captures all six primary archive views. New CI pending; owner visual acceptance remains pending.

Owner rejected archive V14 visual acceptance based on screenshots despite green CI. Reopened approved prototype and replaced archive layout styling with separately loaded versioned scoped stylesheet, rebuilt occupancy section/shelf cards, two-line timeline, print-only template and extra-box dialog; added computed-style and print tests. Full visual parity remains subject to actual browser verification. Prototype unchanged.

Archive V14: Foundation #2032/#2033 failed on obsolete incoming shipment card-list assertions in four HTTP test cases; Dedicated #387 passed. Tests now assert box-level receipt and absence of the removed card list, retaining the existing end-to-end custody and placement assertions. CI pending.

Owner archive V14 second review: replaced native confirms with prototype-style modal, aligned request controls and courier dialog, card badges, composition toggle/table, storage error redirect and occupancy grid. Remaining: receipt and box event enrichment, protected not-found correction, eligibility of unplaced cards, receipt integrity diagnosis. CI pending.

Archive V14 owner review: descending request/shipment timeline, receipt actor and box number, ruCount inflections, aligned regroup checkbox rows, error redirect and specific protected-command error messages. Actual failing regroup data not available; root cause not yet reproduced. CI pending.

Archive V14: Dedicated #390 passed, Foundation #2038 failed on computed justifyContent value. Replaced keyword assertion with measured row/checkbox/text geometry and explicit two-column checkbox grid. New CI pending.


## ЦО V11 — начало реализации (2026-12-03)

По указанию владельца дизайн архива принят в первом приближении; окончательная приёмка V14 не завершена. Исправление серверной перегруппировки отложено. Начата реализация ЦО по неизменённому UX-08-02-CO-APPROVED-V11.html: ролевое меню, геометрия и оформление главной страницы, четыре показателя с пояснениями. Существующие маршруты и серверные подсчёты на этом шаге сохранены; соответствие фильтров и подсчётов V11 проверяется при реализации реестров. Проверки нового коммита ещё не подтверждены.


## ЦО V11 — заявки в архив

CI 8609e51: Foundation 47065960097 и 47065968271, Dedicated 47065959899 — success. Реестр заявок переведён на таблицу V11, фильтры периода и статуса, создание пустого черновика, продолжение черновика, автоматический поиск ФИО, индивидуальные операции состава, связанное отправление и хронология. Используются существующие защищённые команды; SQL-схема и прототипы не изменены. Браузерный сквозной сценарий обновлён под V11. CI нового коммита ещё не подтверждён.


## ЦО V11 — получение карт

CI 361f94a: Foundation #2053/#2054 и Dedicated #398 — success. Ошибки ACL и типа параметра создания черновика исправлены без расширения полномочий. Реестр получения, фильтры, карточка отправления, выбор карт, счётчик, подтверждение и хронология реализованы в 0a97725, 7a61dfa, 9e0963f, 43d7195. Ответственность до подтверждения сохраняет архив. Итоговый CI и визуальная приёмка этого раздела ещё не подтверждены. Следующий раздел — карты ЦО и внешнее хранение.


## ЦО V11 — реестр карт и внешнее хранение

CI fc38f6d: Foundation #2063/#2064 и Dedicated #403 — success. CI 678505b: Foundation #2065/#2066 и Dedicated #404 — success. Реестр карт открывается непосредственно из меню ЦО; реализованы фильтры, карточка, выбор карт, форма внешнего хранения, возврат с комментарием, отображение истории. Действующие защищённые команды сохранены. Тестовые ожидания приведены к V11, проверки переходов и прав сохранены. CI нового коммита и визуальная приёмка не подтверждены.


## ЦО V11 — отправка коробок

CI cf65905: Foundation #2073/#2074 и Dedicated #408 — success. Реестр коробок, статусы, отдельное наполнение с QR и поиском ФИО, списание пустых коробок и подготовка черновика на одной странице перенесены по V11. Тестовые ожидания обновлены. Новый CI и визуальная приёмка не подтверждены.


## ЦО V11 — отправления

CI 74a40e1: Foundation #2075/#2076 и Dedicated #409 — success. Реестр отправлений с фильтрами периода и статуса, список коробок, карточка отправления, передача курьеру и отмена черновика, хронология и переходы с главной реализованы по V11. Учебная имитация приёмки не перенесена. Другие роли сохраняют свои шаблоны. Итоговый CI и визуальная приёмка не подтверждены.


## ЦО V11 — итоговый проход

CI 42d8c28: Foundation #2079/#2080 и Dedicated #411 — success. Все шесть разделов реализованы. При прямой сверке CSS с утверждённым V11 уточнены QR-панель, форма внешнего хранения, индикатор состава коробки, ссылки и хронология. Проверка нового коммита и визуальная пользовательская приёмка остаются открытыми.


CI 7c963c2: Foundation #2081/#2082, Dedicated #412 — success. Browser acceptance screenshots are generated by the tests but were not published by CI. Enable publication of synthetic fixture screenshots for seven days and capture all six CO navigation screens; visual acceptance remains open until actual images are reviewed.


CI da38498: Foundation #2083/#2084 and Dedicated #413 — success. Artifact 15707767912 downloaded; reviewed the CO reference and application home, all six navigation screens and packing detail. Overall composition matches the reference; long synthetic card numbers caused birth-date wrapping. Corrected registry table wrapping and horizontal overflow. Full screen-by-screen visual equivalence and user acceptance remain open; the latest CSS change requires CI and a fresh screenshot.


## Короткие номера заявок P09

CI dd917d3: Foundation #2085/#2086 и Dedicated #414 — success. По решению владельца UUID остаётся внутренним идентификатором; постоянный номер P09-N присваивается PostgreSQL автоматически, начиная с 1. Существующие заявки нумеруются по created_at/id. Номер уникален, не меняется при переходах и не используется повторно после отмены. Отображается в ЦО, архиве, связанных отправлениях и печати. Допустимы пропуски последовательности при откате транзакций. Новый CI не подтверждён.


## CO-V11-FINAL — согласованная доводка

Первый пакет: общие показатели ЦО, активные заявки с главной, видимость отменённых заявок, отметка отсутствия размещения, сброс поиска, прямой переход в новую коробку, сохранение контекста при ошибках упаковки, возврат к реестру после отмены отправления. Браузерный сценарий создания коробки уточнён. CI и остальные пункты CO-V11-FINAL открыты.


CO-V11-FINAL, пакет 2: CI f627d28 — Foundation #2091/#2092, Dedicated #417 success. Уточнены состояния карт, подтверждения передачи и возврата, обязательность комментария возврата на сервере, сохранение карточки, история завершённых циклов, номер полученной карты в хронологии. Добавлены HTTP-проверки возврата и браузерная проверка хронологии. Итоговый CI и снимки остаются открытыми.


## 0063 — upgrade with retained requests

Local acceptance reported pending AFTER constraint-trigger events on a populated 0062 database. The 0063 revision now flushes deferred constraints with SET CONSTRAINTS ALL IMMEDIATE before further DDL, without autocommit or disabling triggers. Revision ID and resulting schema remain unchanged for the already upgraded local stand. Added a committed-data upgrade regression in a separate CI database, preserving chronological numbering and fulfillment/history. New CI pending.


## ЦО V11 — локальная приёмка 2026-12-03

Исправлены пустые границы дат, высота сброса периода, формат истории внешнего хранения, поиск ФИО в реестре, модальные подтверждения и сообщения об ошибках вместо браузерных окон, названия столбцов отправлений. Убраны дублирующие уведомления об успехе в ЦО, когда результат операции виден на экране. Возврат с внешнего хранения подтверждается одним существующим модальным окном. Ответственность P09 отображается согласно утверждённому UX-08-06: назначенный курьер до фактической приёмки, затем получатель. Добавлены проверки HTTP и браузера. CI ожидается.


## Archive V14 — discrepancy closure repair

Local acceptance reported shipment closure blocked by already resolved extra-box observation. Revision 0064 replaces the two trigger functions and protected discrepancy command without touching existing rows or reinstalling triggers. Missing-box effective receipt remains mandatory; new extra observations require an existing non-manifest box. CI adds retained ordinary shipment upgrade and receipt coverage. Verification pending.


## Archive V14 — empty unplaced box writeoff

Exposed existing protected box writeoff on storage detail for active empty unplaced archive boxes, including boxes removed from shelves. No schema change. Modal confirmation, return to unplaced worklist, preservation of history. Protected storage regression checks full/placed rejection and both eligible cases. CI pending.


## Administrator V6 — implementation start

Baseline 786cc27: Foundation #2109/#2110, Dedicated #426 success. Read approved UX-08-04-ADMIN-APPROVED-V6 HTML/CSS/JS. First package aligns home six tiles, heading, explanatory text and navigation title. Analytics remains accessible via account header as a separate workspace; incident route and existing permissions remain unchanged. Browser assertion checks six approved tiles. Next: users, directories, archive structure, global object viewing and security audit. CI pending.


Admin V6 users package 1: baseline 58d35b6 Foundation #2113/#2114 Dedicated #428 success. Implemented six-column user register, automatic name/login search and activity filter, separate creation screen with role-dependent branch and administrator password fields. Existing creation security and server validation retained. HTTP/browser tests adjusted. Profile tabs and remaining directories next; CI pending.


Admin V6 user detail: baseline d7d85a0 all three CI success. Aligned profile, explicit activation/deactivation dialog, role-dependent fields, immutable login, password reset modal, permission status and five-column history. Preserved additional existing archive permissions and password/security checks. Permission changes return to same tab. CI pending.


## Administrator V6 — final acceptance, pass 1

Baseline e32d56c: Foundation #2137/#2138 and Dedicated #440 success. All eight initial UI blocks are implemented, not yet accepted. Removed the legacy administrator search fallback for query-only URLs and fragments; aligned P09 number display with existing numbering and card location with actual shelf/external custody. Added regression for query-only navigation and screenshots for all seven admin navigation entries. New CI pending. Remaining: compare actual screenshots with approved V6, department system-unit editing/status rules, strict section selection at command boundary, object composition/history and access tests, audit object/result accuracy, complete workflow and responsive acceptance. Do not mark V6 closed based solely on CI.


Admin V6 acceptance pass 2: baseline 2e8ba12 all three CI success. Artifact 15866575272 published; visual review still open. Protected shelf create/update now requires an existing active section via revision 0066; regression covers missing section on create/update. Branch mutations return to the selected card. System-unit mutation remains open. New CI pending.


Admin V6 acceptance pass 3: baseline 67451c8 Foundation #2141/#2142 and Dedicated #442 success. Revision 0067 extends protected directory commands to singleton units with immutable type/id, rename/status, audit, active-user/inventory/shipment/request guards and user assignment guard. Added unit card actions and protected runtime test. CI pending; audit presentation and visual acceptance remain open.


Admin V6 acceptance pass 3 CI repair: 98d74f3 Dedicated #443 success; Foundation #2143/#2144 fail during Chromium fixture insertion of active archive users before singleton locations exist. Seed missing singleton locations and flush before creating users; preserve the assignment trigger. Regression checks rejection of reactivation in an inactive unit and success after unit activation. CI pending.


Admin V6 acceptance pass 4: baseline 4c64bd6 Foundation #2145/#2146 and Dedicated #444 success. Audit now displays allowlisted historical object names, explicitly marked current-name fallback, and known successful event outcomes; same presentation in employee history. Added presentation regression. CI pending. Object composition and visual acceptance remain open.


Admin V6 acceptance pass 5: baseline f459a59 Foundation #2147/#2148 and Dedicated #445 success. Global object detail now includes packed cards in shipment manifests, request-item status and historical box cycle memberships including removed cards. Added real shipment workflow assertions for manifest and cycle history. CI pending. Full historical event completeness, all registry detail access tests, screenshot comparison and responsive acceptance remain open. The extra cycle history table is a functional extension to the prototype's conditional composition/history and needs visual acceptance.


Admin V6 acceptance pass 6: baseline 6b0c07c Foundation #2149/#2150 and Dedicated #446 success. Downloaded artifact 15911424685 and visually inspected seven application navigation screenshots and reference home. Main composition/colors close; tile height, table header fill and extra object navigation differ. Scoped CSS correction for tile minimum height and white table headers; generate reference screenshots for all seven screens and employee tabs. Extra operational links remain pending reconciliation with approved recovery permissions. New CI pending; full screen-by-screen comparison not yet completed.


Admin V6 acceptance pass 7: baseline f119ca0 Foundation #2151/#2152 and Dedicated #447 success. Downloaded artifact 15912004051 and reviewed paired screenshots for seven navigation screens. Corrected shell width/grid, heading spacing and tile typography, and moved archive tabs above the registry title as in reference. Capture application and reference at identical 1440x900 viewport and capture all employee tabs. Synthetic data differ, and full-height screenshots may differ in length. Additional object action navigation retained pending reconciliation with existing recovery workflow. New CI pending; visual acceptance remains open.


Admin V6 acceptance pass 8: baseline 27d2669 Foundation #2153/#2154 and Dedicated #448 success. Reviewed 11 paired screenshots from artifact 15913385477 at 1440x900. Registry typography is smaller than reference; detail controls are heavier; employee capture accidentally selected an inactive historical fixture. Corrected scoped typography and responsive shell; select current active archive employee and check permission/reset controls; assert no horizontal document overflow at seven widths on seven navigation screens and four employee tabs. Reference employee is an active admin, application is active archive employee, so content remains role-dependent. Extra search navigation and visual/functional acceptance remain open. CI pending.


Admin V6 acceptance pass 8 CI repair: cf2447c PR Foundation #2156 and Dedicated #449 passed; push Foundation #2155 failed in QR duplicate registration browser scenario. The scan helper waited for a load state that could already be satisfied by the previous document. Arm navigation expectation before Enter, including same-URL reloads. Preserve duplicate registration and packing assertions. New CI pending.


Admin V6 acceptance pass 9: baseline a997b05 Foundation #2157/#2158 and Dedicated #450 success, including 77 responsive overflow assertions. Removed redundant top-level object actions navigation from global search; preserved existing restore/history access in collapsed supplementary disclosure on cards registry. Browser scenario now checks absence of duplicate navigation and opens disclosure before recovery navigation. This disclosure is a deliberate compatibility deviation from the approved read-only reference, pending final acceptance. No role or database changes. New CI pending.


Admin V6 acceptance pass 10: baseline 41b0127 Foundation #2159/#2160 and Dedicated #451 success. Extended authenticated Chromium acceptance with real branch, courier, section and shelf creation, rename, deactivate/reactivate and registry rediscovery; section confirmation handled explicitly. No production changes. CI pending. Employee mutation workflows, object detail coverage and final visual reconciliation remain open; supplementary recovery disclosure is still a documented deviation.


Admin V6 acceptance pass 11: baseline 3454bb8 Foundation #2161/#2162 and Dedicated #452 success, including directory mutation browser scenarios. Added disposable employee creation, profile rename, grant/revoke card_correct and dashboard_view, reset-dialog required password and cancellation, status-dialog cancellation, deactivate/reactivate, history rendering and final deactivation. Actual password reset is not exercised by this addition; object details and visual reconciliation remain open. No production changes. New CI pending.


Admin V6 acceptance pass 12: baseline 58fc4aa Foundation #2163/#2164 and Dedicated #453 success. Added actual password-reset browser flow on disposable account (no-store, session invalidation, temporary credential login, required password change), and global read-only detail checks for real cards, shipments, boxes and requests created in cross-role QR scenario. Captures four detail screenshots, never the temporary password. CI pending. Final visual reconciliation and documented prototype deviations remain open.


Admin V6 acceptance pass 12 CI repair: baseline 9784ae8 Dedicated #454 passed; Foundation #2165/#2166 both failed on two newly added browser assertions. Global shipment register now displays the same № prefix as branch register and accepts searches with or without it. Revoked session test asserts HTTP 401 and Session revoked before navigating explicitly to login, matching existing security contract; verifies dashboard access after mandatory password change. No security logic or prototype changes. New CI pending.


Admin V6 acceptance pass 12 CI repair 2: baseline 26dbf2f Dedicated #455 passed; Foundation #2167/#2168 both report 3 browser tests passed and 1 failed. Actual password reset scenario passed. Shipment detail opens correctly, but composition row filter incorrectly nests a region locator inside each row. Use relative cell locator and assert exactly one box row with nonempty number; preserve all manifest, cycle and request checks. No application changes. New CI pending.


Admin V6 acceptance pass 12 CI repair 3: de72483 Dedicated #456 passed; Foundation #2169/#2170 both fail on missing card in ordinary shipment detail. Root cause: target ordinary shipment manifests are intentionally box-only; direct shipment_cards query misses packed cards. Reuse existing manifest_cards service (draft membership, historical handover events, legacy/card-only manifests) instead of duplicating manifest logic. Preserve cross-role assertion after extraction and add composition diagnostics. No schema or business-rule changes. CI pending.


Admin V6 acceptance pass 13: baseline 6ce3d0d Foundation #2171/#2172 and Dedicated #457 success, including historical box shipment composition and credential reset. Downloaded artifact 15916030283 and reviewed all 11 paired navigation/employee captures at 1440x900. Align profile save/status buttons in one wrapping row without nesting forms; remove redundant employee history heading. Browser assertion added. Still open: reference captures of object details and populated storage, role-matched employee captures, explicit disposition of supplementary recovery navigation and cycle history. Real data, authenticated header, and pagination differ from demo. CI pending; do not close V6 yet.


Admin V6 acceptance pass 14: baseline 788b8be Foundation #2173/#2174 and Dedicated #458 success. Expanded visual evidence to reference archive-role employee (petrov), both populated storage registries and their details, and all four reference object detail screens matching existing application captures. Application storage screenshots use real synthetic records created in the authenticated browser. No prototype or production changes. CI pending; comparison of new pairs and disposition of remaining reference deviations still open.


Admin V6 acceptance pass 15: e45e1e8 Foundation #2175/#2176 and Dedicated #459 success. Downloaded artifact 15916287262 and inspected 19 paired screenshots (38 images). Correct section registry heading/tab order, retain tabs on shelf detail, align save/status controls in one row using independent forms, translate observed raw object event codes in admin details. Remaining deviations: supplementary recovery disclosure, separate box cycle table, additional archive permissions and fixed singleton department display instead of a selector. No changes to approved prototype, permission rules or database. No final acceptance yet; CI pending. Actual synthetic data and reference demo data differ.


Admin V6 acceptance pass 16: baseline 7907084 Foundation #2177/#2178 and Dedicated #460 success. Employee registry, creation and profile now use actual singleton location names and status from PostgreSQL; fixed role-compatible system unit is presented as a disabled single-option selector, without introducing a branch ID or changing assignment rules. Browser regression verifies the selector. Remaining explicit deviations: recovery access, detailed box cycle history, existing archive permissions. No prototype or schema changes. CI pending.


Admin V6 acceptance pass 17: baseline f93be80 Foundation #2179/#2180 and Dedicated #461 success. Reviewed UX-06 object detail contract §§47.8–47.10 and UX-09-04G writeoff mapping: historical box cycles and explicit writeoff grant must remain available, as must authorized card restoration. Grouped existing archive-specific permission controls in a collapsed supplementary disclosure, moved cycle history into a collapsed disclosure after the standard history table; no changes to commands, access rights or data. Browser checks cover opening both disclosures. These are deliberate residual UI deviations, not approval of a revised V6. Existing recovery disclosure remains. Separate historical cycle detail and ordinary shipment manifest scope require further contract reconciliation (UX-06 §47.9). CI pending.


Admin V6 acceptance pass 18: f6d277a Foundation #2181/#2182 and Dedicated #462 success. UX-06 §47.9 requires summary-only previous cycles and independently authorized drill-down. Implemented admin-only historical cycle route scoped to box and immutable closed cycle ID; list returns dates/count only, detail returns membership records and explicitly linked events; no-store. Browser asserts no card number in summary, correct historical membership, mismatched box 404 and archive role denial. Event completeness requires audit of actual cycle payload keys; ordinary shipment manifest scope and recovery/permission UI deviations remain open. No schema or prototype change. CI pending.


Admin V6 acceptance pass 19: ca103f6 Foundation #2183/#2184 and Dedicated #463 success. Inspected packing migrations 0032 and 0037: lifecycle events use cycle_id, while card add/remove events have box_id but no cycle ID. Historical cycle timeline now projects persisted cycle and membership timestamps directly, includes other explicitly cycle-linked box events, avoids duplicate lifecycle rows and avoids unsafe timestamp-window inference. Browser regression requires start/end and add/remove history. No database or approved prototype changes. Actor projection and other event types without explicit linkage remain open; ordinary shipment manifest scope and residual UI deviations remain open. CI pending.


Admin V6 acceptance pass 20: 81fdc9b Foundation #2185/#2186 and Dedicated #464 success. Historical cycle timeline now projects actual actor IDs from cycle/membership records and explicitly linked domain events, resolving names in a bounded query. Current account names are explicitly labelled, missing actors are not invented. Browser assertions cover populated actor cells for four lifecycle operations. No migration or prototype change. Historical actor-name snapshots, ordinary shipment manifest scope and residual UI deviations remain open. CI pending.


## Administrator V6 — implementation handoff (2026-12-05)

99d6dcd: Foundation #2187/#2188 and Dedicated #465 success. Main admin screens, directory/user operations, credential reset, read-only object details, cycle authorization and responsive checks implemented and verified in isolated CI. 19 paired visual screens reviewed in prior pass. Per owner direction, stop further scope expansion and move to next approved interface. Implementation package complete for handoff, not a claim of exact visual equivalence or final user acceptance. Retained existing recovery and archive permissions disclosures and separate cycle detail (previously agreed business functionality); their presentation is not independently approved. Deferred: historical actor-name snapshots, remaining cycle-event detail, ordinary shipment projection contract reconciliation, and final user visual acceptance. No prototype revision or production authorization.

## Analytics V5 — implementation start

Read approved UX-08-05-ANALYTICS-APPROVED-V5 and current analytics template. First bounded package: two-column queue tiles, units, automatic period/route filters, unplaced tile links to existing storage registry for authorized roles. CO retains existing aggregate queue access until storage authorization is reconciled with V5. No schema or business-rule changes. Next: storage view and analytics navigation against V5, then CI and concise acceptance. CI pending.


Analytics V5 CI repair: de095cd Dedicated #466 success; Foundation #2189/#2190 both fail test_analytics_role_grant_and_filters (38 passed, 1 failed) because template user is undefined. Pass explicit can_open_storage flag from existing authenticated role; preserve existing authorization and CO queue fallback. No schema or prototype changes. New CI pending.


Analytics V5 storage: e2bbfa3 Foundation #2191/#2192 and Dedicated #467 success. Dedicated read-only analytics storage route/template, V5 section/shelf/box tiles, table, filters, reset, metrics and inline card number/name detail. Authorized CO now uses the analytics-only route according to approved V5; ordinary archive storage unchanged. HTTP regression covers authorized CO and separation from operational storage. CI pending. No schema/prototype changes. Pagination retained for real inventory.


## Local owner acceptance — targeted UI corrections

Owner reported registry action spacing, overlapping back/title controls, branch deactivation JSON error, courier button wording and action alignment, missing actor and three untranslated object events, analytics sorting spacing. Fixed these only: shared admin spacing, inline branch refusal on same card (transaction rollback preserved), courier actions, actor snapshot/current-name fallback and three event labels, analytics sorting gap. Adjusted existing tests. No prototype, schema or business-rule changes. Analytics development remains paused pending owner admin acceptance. CI pending.

Local owner acceptance follow-up: system unit (archive/CO) deactivation refusal previously returned raw HTTP 409 JSON. Redirect to the same system unit card with existing inline error display after rollback; replace branch-specific wording with subdivision wording. Browser regression covers both units with active employees. No business rules, schema or prototype changes. CI pending.


## Owner acceptance and analytics V5 continuation

Owner accepted administrator V6 in first approximation on 2026-12-05 after local corrections; 3ff2097 Foundation #2197/#2198 and Dedicated #470 passed. Close current administrator implementation/initial acceptance; previously recorded noncritical items remain deferred. Resume analytics V5 only. Complete storage navigation for all authorized analytics users, selected section/shelf and view styling, basic browser navigation and map/table captures. Existing server authorization unchanged. CI and owner visual acceptance of analytics pending. No schema or approved prototype changes.

Analytics V5 owner local acceptance: move existing permission-gated analytics entry on archive and CO home screens into the shared account header, identical markup to administrator link; remove duplicate main-content button. Existing server authorization unchanged. Tests cover no grant and granted access for both roles, plus CO revocation. Scope limited to home pages where existing analytics_allowed context is available; other operational screens unchanged. CI pending.

Owner local acceptance follow-up: expose existing card search from branch packing, CO custody and archive storage; expose writeoff requests from CO custody and archive requests; add grant-gated correction dialog to placed archive box card with existing command and return to same card. Preserve primary navigation and backend guards. Browser assertions cover entry links. No new business rules or schema/prototype changes. CI pending; actual granted operations still require local acceptance.

Owner approved moving the grant-gated placement correction into secondary box actions (ellipsis), labeled «Исправить размещение». Clarify that the actual shelf is recorded without physically moving the box. Existing correction form, reason codes, primary operations and backend authorization unchanged. Template commit e58cd4e; browser/CI and local acceptance pending.
