# The Python server and its Swift origins

PrimeTime's server was written in Swift and ported to Python in December 2026. The plan and decisions live in Foundry:
`PrimeTime - Development Plan.md` § "2026-12-11 — Python port plan" and `PrimeTime - Decisions.md` § "2026-12-11 — Python port scope".

The Swift sources were removed in plan step 10. Comments in this package still name Swift files, types and
behavior (`# SWIFT-PARITY:` marks a Swift quirk kept on purpose). To read the Swift code they refer to, use the last
commit that has it: `git show 46dfa93:Sources/PrimeTimeServer/<Folder>/<FileName>.swift`. The rules below are the
rules of the port; the "same behavior" rule ends with it, and later fixes may change Swift-parity behavior on purpose.

## Hard rules

- **Python 3.13, standard library only.** No pip packages, not even for tests or tooling. Tests use `unittest`.
- **Same behavior.** This is a language port, not a redesign. Keep every HTTP route, JSON field name, status code, error
  message, SQL statement, file format and environment variable. If the Swift code has a bug, port it as-is and add a
  `# SWIFT-PARITY:` comment describing it; fixes come after the port. The one exception is noted in a task brief.
  A query or algorithm may differ from Swift when that is needed to meet the "no slower than Swift" rule, provided
  the output is identical (proved by tests and the side-by-side harness `Scripts/compare-servers.py`, in git history at `46dfa93`). Mark it with a `# PERFORMANCE:` comment.
- **Schema 12, no new migrations.** The Python server opens schema-12 databases and creates fresh ones. It refuses
  schema 1–11 (start the last Swift image, `sha-7221078`, once to upgrade) and anything newer than 12.
- **Byte-identical where bytes are stored or hashed**: `channels.program_hash` fingerprints, `airings.cursor` JSON, the
  seeded shuffle, FNV-1a and SplitMix64 (mask every step to 64 bits: `& 0xFFFF_FFFF_FFFF_FFFF`), backups, and any
  JSON written with `.sortedKeys`. Use `primetime.swiftjson` for all of these.
- **Credential safety.** Never log, print or put in an error message an API key, password, token, `credentials.json`
  contents, upstream URL with secrets, or media paths from Jellyfin. Keep the Swift code's existing scrubbing.
- **No secrets or private data in tests or fixtures.** The private NAS copy at
  `/Users/andrewkfb/Code/.primetime-testdata/` may be read by tests that skip when it is missing. Never copy it into
  the repository, print rows from it, or send it anywhere.

## Layout

One Python module per Swift file, snake_case, mirroring the Swift folders:

| Swift | Python |
| --- | --- |
| `Sources/PrimeTimeServer/App.swift` | `primetime/app.py` |
| `Sources/PrimeTimeServer/Configuration.swift` | `primetime/configuration.py` |
| `Sources/PrimeTimeServer/<Folder>/<FileName>.swift` | `primetime/<folder>/<file_name>.py` (e.g. `Rules/RuleEngine.swift` → `primetime/rules/rule_engine.py`) |
| `Sources/PrimeTimeCore/<FileName>.swift` | `primetime/core/<file_name>.py` |
| `Tests/PrimeTimeServerTests/<Name>Tests.swift` | `Tests/Python/test_<name>.py` |

Python-only modules: `primetime/swiftjson.py` (Swift-compatible JSON), `primetime/web.py` (HTTP server and router),
`primetime/util.py` (small shared helpers such as `iso_now`). Every folder has an `__init__.py`. Use absolute imports
(`from primetime.database.sqlite import Database`). Keep Swift type names in PascalCase and functions in snake_case;
keep a Swift name in a docstring or comment when the Python name differs.

Run everything from the repository root:

```sh
PYTHONPATH=Sources python3 -m unittest discover -s Tests/Python -t Tests/Python
Scripts/primetime-server                           # the server, as the image runs it
Scripts/dev-server.sh                              # the server with a local dev config
Scripts/test.sh                                    # everything CI runs
```

## Conventions

- **Concurrency.** Swift `async` handlers become ordinary functions run on `ThreadingHTTPServer` threads. Swift actors
  and locks become a `threading.Lock`/`RLock` guarding the same state. Background `Task`s become daemon threads that
  watch a `threading.Event` for shutdown.
- **Database.** `primetime.database.sqlite.Database` mirrors the Swift `Database`: `execute`, `run(sql, *values) ->
  changes`, `query(sql, *values) -> list[Row]`, `insert(...) -> rowid`, `transaction(fn)`, `with_lock(fn)`,
  `snapshot(path)`, `schema_version`, `migrate()`, `cached_rule_index`. `Row` has `int/int64/double/string/bool(column)`
  accessors with the Swift semantics (a wrong type returns `None`).
- **Codable.** Port Swift `Codable` structs as `@dataclass`es. `primetime.swiftjson` provides `to_json_value(obj)` (dataclass
  fields in declaration order, `None` omitted the way synthesized `Codable` omits nil, `StrEnum` as its value, nested
  dataclasses/lists/dicts) and `decode(cls, value)` (required fields must be present, primitives type-checked, unknown
  keys ignored, `DecodeError` on failure). When a Swift type has a custom `encode(to:)`/`init(from:)` or `CodingKeys`,
  port it by hand with `to_json`/`from_json` methods, which the helpers use when present.
- **API JSON.** Responses are encoded like Hummingbird's default encoder: compact, `/` escaped as `\/`, struct field
  order, ISO 8601 dates (`2026-12-11T05:51:57Z`), `Content-Type: application/json; charset=utf-8`. Clients do not rely on
  key order, but the escaping and number formats must match.
- **Errors.** Raise `primetime.web.HTTPError(status, message)`; it becomes `{"error":{"message":"…"}}`. An undecodable
  body is a 400 with the Swift wording (see `web.py`). Unknown routes return a bare 404 with an empty body.
- **Time.** Use `zoneinfo` with the process `TZ` (default `America/New_York` in the image) wherever Swift used
  `Calendar.current`/`TimeZone.current`. Swift `Date().timeIntervalSince1970` → `time.time()`. `isoNow()` →
  `primetime.util.iso_now()` (UTC, whole seconds, `Z`).
- **Tests.** Port each Swift test case to a `unittest` method with the same name in snake_case, keeping its assertions.
  Shared fixtures go in `Tests/Python/support.py`. Golden files under `Tests/Contracts/` were made by the Swift server and must
  not change.
