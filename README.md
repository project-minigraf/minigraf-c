# minigraf-c

C bindings for [Minigraf](https://github.com/project-minigraf/minigraf), a
single-file graph database with bi-temporal queries and no separate server.

## Installation

This branch documents the 3.x API. For the latest stable 2.x release, follow
the [2.x guide](https://github.com/project-minigraf/minigraf-c/blob/v2.x/README.md).
To install a 3.x prerelease, choose its exact tag on the
[releases page](https://github.com/project-minigraf/minigraf-c/releases) once
it is published, then download the archive for your platform:

| Platform | Archive |
|---|---|
| Linux x86_64 | `minigraf-c-<version>-linux-x86_64.tar.gz` |
| Linux aarch64 | `minigraf-c-<version>-linux-aarch64.tar.gz` |
| macOS universal | `minigraf-c-<version>-macos-universal2.tar.gz` |
| Windows x86_64 | `minigraf-c-<version>-windows-x86_64.zip` |

Each archive contains the shared library (`libminigraf.so`, `libminigraf.dylib` or
`minigraf.dll`), `include/minigraf.h` and the license files. The Windows archive also has
`minigraf.dll.lib`, the import library MSVC links against. The Linux libraries need glibc
2.17 or later.

## Quick start

```c
#include "minigraf.h"
#include <stdio.h>

int main(void) {
    MiniGrafDb *db = minigraf_open_in_memory();
    char *result = minigraf_execute(db, "(transact [[:alice :name \"Alice\"]])");
    printf("%s\n", result);
    minigraf_string_free(result);
    minigraf_close(db);
    return 0;
}
```

Compile, from the unpacked archive:

- Linux and macOS: `cc -o example example.c -Iinclude -L. -lminigraf -Wl,-rpath,.`
- Windows (MSVC): `cl /Iinclude example.c minigraf.dll.lib`, with `minigraf.dll` next to `example.exe`

## What to free and when

- Strings returned by `minigraf_execute`, `minigraf_cursor_vars`,
  `minigraf_cursor_next_batch` and `minigraf_fact_log_next_batch`, and messages stored
  in an `error_out`, must be freed with `minigraf_string_free`.
- Databases must be closed with `minigraf_close`; cursors, fact logs, log writers and
  prepared queries must be freed with `minigraf_cursor_free`, `minigraf_fact_log_free`,
  `minigraf_log_writer_free` and `minigraf_prepared_free`. `minigraf_close` releases
  the database's prepared queries (later calls fail with `API-018`), cursors
  (including prepared-query cursors) and fact logs, so its path can be reopened
  immediately. Released cursors and logs return NULL without error from
  `next_batch`. Each handle must still be freed, which is safe after close.
- Strings returned by the `*_last_error` functions belong to the object and are valid
  until its next call. Every error message starts with its code, such as `[API-015]`, except
  a call to a cursor from its own batch (see [User functions](#user-functions)).
- Incoming-reference results own their strings until `minigraf_incoming_refs_free`;
  never pass these strings to `minigraf_string_free`. Their lifetime is independent
  of the transaction and database.
- Passing `NULL` to any function is safe (no-op or returns NULL/error).

## API

| Function | Description |
|---|---|
| `minigraf_open(path)` | Open a file-backed database |
| `minigraf_open_in_memory()` | Open an in-memory database |
| `minigraf_execute(db, datalog)` | Execute Datalog, returns JSON string |
| `minigraf_string_free(s)` | Free a string returned by `execute` |
| `minigraf_checkpoint(db)` | Flush WAL to disk; returns 0 on success |
| `minigraf_last_error(db)` | Return last error message (valid until next call) |
| `minigraf_close(db)` | Close the database and release its dependent objects. You still need to free each of their handles. |
| `minigraf_open_with_options(path, options_json, &err)` | Open with options (`read_only`, `page_cache_size`, `allow_unlocked`, `wal_checkpoint_threshold`, `max_derived_facts`, `max_results`, `synchronous`: `"full"`/`"normal"`, `query_memory_limit`: bytes one query may hold, else `QRY-012`, default no limit, `allow_overrides`, `transaction_chunk_facts`, `max_iterations`: see below); NULL options = defaults; on error returns NULL and stores the message in `err` |
| `minigraf_overridable_defaults()` | The override list used when `allow_overrides` is absent, as a JSON array; free it with `minigraf_string_free` |
| `minigraf_current_tx_count(db, &out)` | The transaction counter `:as-of N` compares against |
| `minigraf_query(db, datalog)` | Open a cursor; its answer is fixed when it opens |
| `minigraf_cursor_vars(c)` | The `:find` variables, as a JSON array |
| `minigraf_cursor_next_batch(c, n)` | Up to `n` rows as JSON (like `execute`'s `results`); NULL at the end or on error (`minigraf_cursor_last_error`) |
| `minigraf_cursor_snapshot_version(c, &out)` | The newest transaction number in the history it reads (see [Read and commit versions](#read-and-commit-versions)); 0 on success, -1 on error (`minigraf_cursor_last_error`) |
| `minigraf_cursor_free(c)` | Close and free a cursor |
| `minigraf_fact_log(db, filter_json)` | Stream every fact version; filter keys `attributes`, `attribute_prefixes`, `entities`, `tx_from`, `tx_to`, `order` (`"tx"`/`"storage"`), `window`; NULL = all |
| `minigraf_fact_log_next_batch(log, n)` | Up to `n` records as a JSON array (see below); NULL at the end or on error (`minigraf_fact_log_last_error`) |
| `minigraf_fact_log_free(log)` | Close a fact log, releasing the database |
| `minigraf_log_writer_create(path, options_json, &err)` | Start building a new file from records (`STG-043` if it exists) |
| `minigraf_log_writer_append(w, record_json)` / `_append_batch(w, records_json)` | Append records in transaction order; a rejected batch record's error ends with `(batch index N)` |
| `minigraf_log_writer_advance_tx_count(w, n)` / `_tx_count(w, &out)` | Raise / read the writer's transaction counter |
| `minigraf_log_writer_finish(w)` | Commit and rename the file into place; later calls fail with `API-018` |
| `minigraf_log_writer_last_error(w)` | The error of the writer's last call |
| `minigraf_log_writer_free(w)` | Free the writer; an unfinished build is abandoned and leaves no file |
| `minigraf_prepare(db, datalog)` | Parse a query with `$slots` once; NULL on error (`minigraf_last_error`: `API-005`–`007` for a non-query, `API-023` for an attribute slot) |
| `minigraf_prepared_execute(pq, bindings_json)` | Run it with `bindings_json` (see below; NULL = `{}`) and return JSON like `execute`; NULL on error (`minigraf_prepared_last_error`) |
| `minigraf_prepared_query(pq, bindings_json)` | Run it and return a cursor |
| `minigraf_prepared_last_error(pq)` | The error of its last call: `API-017` (bad bindings), `API-022` (missing slot), `API-024` (wrong kind), `API-018` (database closed) |
| `minigraf_prepared_with_max_derived_facts(pq, n)` / `_with_query_memory_limit(pq, bytes)` / `_with_max_iterations(pq, n)` | A new prepared query with that limit; `pq` is unchanged; NULL on error (`minigraf_prepared_last_error(pq)`) |
| `minigraf_prepared_free(pq)` | Free a prepared query, also after `minigraf_close` |
| `minigraf_register_predicate(db, name, f, user_data, destroy)` | Register a predicate (see User functions); 0 on success, -1 on error (`minigraf_last_error`) |
| `minigraf_register_aggregate(db, name, init, step, finish, acc_free, user_data, destroy)` | Register an aggregate |
| `minigraf_udf_error(ctx, message)` / `minigraf_udf_result(ctx, value_json)` | From inside a callback: fail the call / set `finish`'s result |

A fact record is `{"entity": "<uuid>", "attribute": ":a/b", "value": {"type": "string", "value": "x"},
"tx_count": 1, "tx_id": 1700000000000, "valid_from": 1700000000000, "valid_to": 9223372036854775807,
"asserted": true}`. Value types are `string`, `integer`, `float`, `boolean`, `ref` (a UUID string),
`keyword` and `null` (no `value`), so a record is written back exactly. A `valid_to` of
9223372036854775807 means forever. The batches `minigraf_fact_log_next_batch` returns can be passed
straight to `minigraf_log_writer_append_batch`; see `tests/c/etl_smoke.c`.

Bindings are a JSON object of slot name (without the `$`) to bind value: `true`/`false`, a
number (an integer when it has no fraction or exponent, so `2` is an integer and `2.0` a float),
a string, `null`, or a typed object: a value type above (`{"type": "keyword", "value": ":k"}`),
`{"type": "entity", "value": "<uuid>"}`, `{"type": "txCount", "value": 5}` or
`{"type": "timestamp", "value": 1700000000000}` for `:as-of`, and `{"type": "anyValidTime"}`
for `:valid-at`. A set, for `in?` and the other set predicates or a set-valued attribute, is
`{"type": "set", "value": [1, 2, {"type": "keyword", "value": ":k"}]}`: its elements are plain
values or typed value objects. An element of another kind is `API-017` and a set inside a set
`API-021`; a plain array is not a set. Set values come back as JSON arrays from
`minigraf_execute` and as `{"type": "set", "value": [...]}` in fact records.

```c
MiniGrafPrepared *pq = minigraf_prepare(db, "(query [:find ?n :where [?e :age $age] [?e :name ?n]])");
char *thirty = minigraf_prepared_execute(pq, "{\"age\": 30}");
minigraf_string_free(thirty);
minigraf_prepared_free(pq);
```

### Override list and limits

Query text may override some settings with keywords such as `:max-derived-facts 1000`.
`"allow_overrides"` lists the keywords it may use, by name: `"max_derived_facts"`,
`"max_results"`, `"query_memory_limit"`, `"max_iterations"`. A missing key keeps the
defaults, which `minigraf_overridable_defaults()` returns as read from the core library
(today `["max_derived_facts","max_results","max_iterations"]`). The list replaces the defaults. Use
`[]` to disallow query-text overrides. A query that includes one fails with `API-025`
in `minigraf_execute`, `minigraf_query`, and `minigraf_prepare`. An unknown option name
in the list or an invalid `"synchronous"` value causes open to return NULL and
store an `API-017` message in `err`.

`"max_iterations"` is the most rounds each stratum of a rule query may run (default
1,000,000; more fail with `INT-020`). `"transaction_chunk_facts"` is how many facts one
transaction on a file database stages before it is written in chunks (default 65,536,
clamped to 1..=1,000,000). A negative count is `API-017`.

```c
MiniGrafDb *db = minigraf_open_with_options("app.graph",
    "{\"allow_overrides\": [\"max_derived_facts\", \"max_results\", \"max_iterations\", \"query_memory_limit\"],"
    " \"max_iterations\": 10000, \"transaction_chunk_facts\": 16384}", &err);
```

`minigraf_prepared_with_max_derived_facts(pq, n)`, `minigraf_prepared_with_query_memory_limit(pq, bytes)`
and `minigraf_prepared_with_max_iterations(pq, n)` each return a new prepared query with that
limit; `pq` is unchanged. The `"allow_overrides"` setting does not restrict these
setters. If the query text includes a permitted override, it takes precedence. `SIZE_MAX` means no
limit. Free the new query with `minigraf_prepared_free`, before or after `pq`; after
`minigraf_close` of its database it fails with `API-018`, as every prepared query does.

```c
MiniGrafPrepared *reach = minigraf_prepare(db, "(query [:find ?x ?y :where (reach ?x ?y)])");
MiniGrafPrepared *small = minigraf_prepared_with_max_derived_facts(reach, 10000);
char *rows = minigraf_prepared_execute(small, NULL);  /* NULL with INT-020 past the limit */
minigraf_string_free(rows);
minigraf_prepared_free(small);
minigraf_prepared_free(reach);
```

## User functions

Specified in minigraf's
[`docs/superpowers/specs/2026-10-24-udf-uniffi-design.md`](https://github.com/project-minigraf/minigraf/blob/v3/docs/superpowers/specs/2026-10-24-udf-uniffi-design.md)
§6.2. As with SQLite's `sqlite3_create_function`, a function is a function pointer, a
`void *user_data` and an optional destructor, and a callback sets its result or error
through a `MiniGrafUdfContext`. Neither side frees a string the
other allocated.

```c
/* adult?: 1 true, 0 false, -1 failed. */
static int adult(MiniGrafUdfContext *ctx, void *user_data, const char *value_json) {
    long long n;
    if (sscanf(value_json, "{\"type\":\"integer\",\"value\":%lld}", &n) != 1) {
        minigraf_udf_error(ctx, "not an integer");
        return -1;
    }
    return n >= 18;
}

/* product: one accumulator per group, freed with acc_free (here free). */
static void *product_new(MiniGrafUdfContext *ctx, void *user_data) {
    long long *acc = malloc(sizeof *acc);
    if (acc) *acc = 1;
    return acc; /* NULL fails the call */
}
static int product_step(MiniGrafUdfContext *ctx, void *acc, const char *value_json) {
    long long n;
    if (sscanf(value_json, "{\"type\":\"integer\",\"value\":%lld}", &n) != 1) return -1;
    *(long long *)acc *= n;
    return 0;
}
static int product_finish(MiniGrafUdfContext *ctx, void *acc, int64_t count) {
    char json[64];
    snprintf(json, sizeof json, "{\"type\":\"integer\",\"value\":%lld}", *(long long *)acc);
    minigraf_udf_result(ctx, json);
    return 0;
}

minigraf_register_predicate(db, "adult?", adult, NULL, NULL);
minigraf_register_aggregate(db, "product", product_new, product_step, product_finish,
                            free, NULL, NULL);
char *r = minigraf_execute(db,
    "(query [:find (product ?a) :where [?e :age ?a] [(adult? ?a)]])");
```

- A predicate is called in Datalog as `[(name ?v)]` and returns 1 (true), 0 (false) or -1
  (failed). An aggregate is used as `(name ?v)` in `:find` or with `:over`: `init` makes one
  accumulator per group or window partition, `step` adds a value (0 ok, -1 failed) and
  `finish(ctx, acc, count)` sets the aggregate with `minigraf_udf_result` (0 ok, -1 failed),
  where `count` is the number of values passed to `step`. A grouped aggregate skips
  `nil` inputs and yields `nil` if no inputs remain. A window passes every value to
  `step` and calls `finish` once per set of peer rows.
- **Values** cross as typed JSON, the fact records' `{"type": "integer", "value": 30}` form
  (sets as `{"type": "set", "value": [...]}`). `value_json` is valid during the call only.
- **Failures.** A failing call stops the query with `QRY-014`, whose message is the one given
  to `minigraf_udf_error`; it is never read as false or a missing value. The call fails when
  the callback calls `minigraf_udf_error`, whatever it then returns; when it returns -1
  (message `user function failed`); when it returns any other code it does not define; when
  `init` returns NULL; and when `finish` sets no result, JSON that is not a typed value, or a
  `ref` whose value is not a UUID. A `ctx` is valid only during the call it was passed to.
- **Lifecycle.** `destroy(user_data)`, if not NULL, runs when the last reference to the
  function drops. `minigraf_close` releases the references held by the database and its
  cursors, fact logs and prepared queries. Until `destroy` runs, `user_data` must stay valid. A registration that
  fails (`API-017` for a NULL argument, `INT-040` for a name that is taken) runs `destroy`
  before it returns. `acc_free(acc)`, if not NULL, runs when the query drops the accumulator:
  after `finish`, on an error, or at an early `minigraf_cursor_free`. There is no
  unregister. Predicates and aggregates have separate names. A query sees the functions
  registered when it opened.
- **Threading.** A callback runs on the thread that calls `minigraf_execute`,
  `minigraf_cursor_next_batch` or a prepared query's execute or cursor. Queries on different
  threads may call the same function at once, so the callbacks and `user_data` must be safe to
  use from any thread that queries the database. One accumulator is used by one query on one
  thread at a time. `destroy` and `acc_free` run on the thread that drops the last reference.
- **Cost.** Each call is one C function call and one JSON encoding of the value.
- **Re-entry.** A callback may query the same database, open a cursor, write, or register
  another function: no lock of the handle is held while the core runs. A callback must not
  close the database it runs on. In a transaction statement, such a close is refused
  with `INT-001` in `minigraf_last_error(db)` and leaves the database open. Nor may a callback
  free the cursor whose batch runs it. `minigraf_cursor_next_batch` and
  `minigraf_cursor_snapshot_version` on that cursor fail with "the cursor is already reading
  a batch".

## Write transactions

A write transaction stages several `transact`, `retract` and `query` statements, with
queries seeing what it staged, and then commits them as one transaction or rolls them
back (minigraf#824, v3.0.0).

```c
MiniGrafTx *tx = minigraf_begin_write(db, "{\"chunk_facts\": 10000}");
if (!tx) { fprintf(stderr, "%s\n", minigraf_last_error(db)); return 1; }
char *r = minigraf_tx_execute(tx, "(transact [[:alice :balance 70] [:bob :balance 80]])");
if (r) {
    minigraf_string_free(r);
    if (minigraf_tx_commit(tx) != 0) fprintf(stderr, "%s\n", minigraf_tx_last_error(tx));
}
minigraf_tx_free(tx); /* rolls back if it is still open */
```

- `minigraf_begin_write(db, options_json)`: `options_json` is NULL or a JSON object with
  `"synchronous"` (`"full"` / `"normal"`, this commit's WAL sync) and `"chunk_facts"`
  (facts staged before a file database writes the transaction in chunks); an absent key
  is the database's value, an unknown key or a negative count API-017. NULL on error
  (`minigraf_last_error(db)`): API-014 on a read-only database.
- `minigraf_tx_execute(tx, datalog)` returns what `minigraf_execute` returns (free it
  with `minigraf_string_free`); a staged write returns `{"ok":true}`. A statement that
  fails returns NULL (`minigraf_tx_last_error(tx)`), stages nothing and leaves the
  transaction open. There are no cursors or prepared queries inside a transaction.
  Reentry (`INT-001`) and finished state (`API-018`) are now checked before
  decoding `datalog`: NULL or invalid UTF-8 Datalog on a finished transaction
  returns `API-018`, where it previously returned `API-017`.
- `minigraf_tx_commit(tx)` (0 or -1) applies everything as one transaction. An error does
  not mean that the changes were rolled back: checkpointing and WAL cleanup can fail after
  the changes are applied. `minigraf_tx_rollback(tx)` discards them. After either, the
  transaction is finished: `minigraf_tx_execute`, `minigraf_tx_execute_with`,
  `minigraf_tx_incoming_refs`, `minigraf_tx_commit` and `minigraf_tx_commit_with_version`
  fail with API-018, and `minigraf_tx_rollback` does nothing and returns 0.
- `minigraf_tx_free(tx)` rolls back an open transaction and frees it; NULL is a no-op.
  Commit is always explicit.
- `minigraf_close(db)` rolls back any open transaction. Later calls on
  the ended transaction behave as described above for commit and rollback.
  The transaction's `MiniGrafTx*` still needs to be freed. That is safe after
  closing the database.
  Close from a user function in a running statement of that transaction does nothing
  and sets `INT-001` in `minigraf_last_error(db)`; close the database after the statement
  returns. This also applies when the statement runs on a different thread from begin.
- Several threads may use the transaction handle, but its calls run one at a time.
- An open transaction holds the database's write lock until it finishes, so end every
  transaction explicitly or through `minigraf_tx_free`. On the thread that began it, database
  calls (`minigraf_execute`, `minigraf_query`, `minigraf_prepare`, `minigraf_fact_log`, `minigraf_checkpoint`, another `minigraf_begin_write`, prepared queries) fail with INT-001, and so do user functions its statements run. A user function that calls the transaction it runs in (`minigraf_tx_execute`, `minigraf_tx_execute_with`, `minigraf_tx_incoming_refs`, `minigraf_tx_commit`, `minigraf_tx_commit_with_version`, `minigraf_tx_rollback`) gets INT-001 too. On
  other threads, writes and attempts to begin a transaction wait until this one
  ends. Queries can still read committed data. Use a transaction on the thread that began it: a thread that uses one it did
  not begin and then writes through the database waits on that transaction.
- Rules registered inside a transaction stay registered after a rollback.

### Bounded updates and typed execution

```c
char *minigraf_tx_execute_with(MiniGrafTx *tx, const char *datalog,
                               const char *bindings_json);
```

Runs a query or bounded update with the same JSON bind forms as
`minigraf_prepared_execute`: plain values or typed `{ "type", "value" }` objects.
NULL bindings mean `{}`. Slot names omit `$`. Returns the same JSON as
`minigraf_tx_execute` (`{"ok":true}` for an update); free it with
`minigraf_string_free`. Failure returns NULL and sets `minigraf_tx_last_error`;
a later success clears that error. A NULL transaction returns NULL.

Literal updates use `minigraf_tx_execute`. Updates require an explicit write
transaction; database-level execute/prepare reject them with API-028. Both
`:max-work` and `:max-writes` are required, and zero is a real cap. Bind a template
attribute as a Keyword and budget slots as integers. Nothing is staged on failure;
earlier statements stay. Retry with larger budgets after QRY-016 or QRY-017.

```c
MiniGrafDb *db = minigraf_open("tasks.graph");
MiniGrafTx *tx = minigraf_begin_write(db, "{\"chunk_facts\":4}");
char *r = minigraf_tx_execute(tx,
    "(transact [[:a :task/status :draft] [:b :task/status :draft] [:c :task/status :draft]])");
minigraf_string_free(r);
const char *update =
    "(update [:where [?e :task/status :draft]"
    " :retract [[?e $attr :draft]] :assert [[?e $attr $status]]"
    " :max-work $work :max-writes $writes])";
const char *bindings =
    "{\"attr\":{\"type\":\"keyword\",\"value\":\":task/status\"},"
    "\"status\":{\"type\":\"keyword\",\"value\":\":ready\"},\"work\":1000,\"writes\":6}";
r = minigraf_tx_execute_with(tx, update, bindings);
if (r) {
    minigraf_string_free(r);
    r = minigraf_tx_execute_with(tx,
        "(query [:find ?s :where [?e :task/status $status] [?e :task/status ?s] [(keyword? ?s)]])",
        bindings); /* results: [[":ready"],[":ready"],[":ready"]] */
    minigraf_string_free(r);
    minigraf_tx_commit(tx);
} else {
    fprintf(stderr, "%s\n", minigraf_tx_last_error(tx));
    minigraf_tx_rollback(tx);
}
minigraf_tx_free(tx);
minigraf_close(db);
db = minigraf_open("tasks.graph"); /* committed statuses remain :ready */
minigraf_close(db);
```

Errors retain core codes: PRS-126..129 (update syntax, missing budgets and template
variables), PRS-115 (negative cap), QRY-016 (work exhausted), QRY-017 (write cap),
QRY-018 (assert/retract conflict), QRY-019 (UDF in update, never invoked), QRY-020
(invalid instantiated template), API-022..024 (missing, misplaced or wrong-kind
bindings), API-025 (override denied), API-019 (invalid time window), and QRY-012
(query memory limit). Other commands through this method give API-029; unfilled
slots through `minigraf_tx_execute` give API-010. NULL Datalog, invalid UTF-8 and
malformed bind JSON give API-017; existing bind conversion errors retain
API-017/API-021. Reentry is INT-001, then finished/closed is API-018, before
argument decoding. Queries through the method may call registered UDFs, which
cannot call back into their own transaction.

See the [core update reference](https://github.com/project-minigraf/minigraf/blob/main/docs/CONFIGURATION.md#derived-write-budgets)
and [error reference](https://github.com/project-minigraf/minigraf/blob/main/docs/ERROR_REFERENCE.md).

### Read and commit versions

To tell whether a read included a write, compare two transaction numbers from the same
open database (minigraf#1031, first in the next 3.0.0-line release):

```c
MiniGrafTx *tx = minigraf_begin_write(db, NULL);
minigraf_string_free(minigraf_tx_execute(tx, "(transact [[:alice :balance 90]])"));
bool has_version;
uint64_t committed, read;
int ok = minigraf_tx_commit_with_version(tx, &has_version, &committed) == 0;
minigraf_tx_free(tx);

MiniGrafCursor *c = minigraf_query(db, "(query [:find ?b :where [:alice :balance ?b]])");
if (ok && has_version && minigraf_cursor_snapshot_version(c, &read) == 0 && read >= committed) {
    /* The history this query reads includes the commit, even if a filter hides its facts. */
}
minigraf_cursor_free(c);
```

- `minigraf_cursor_snapshot_version(c, &out)` gives the newest transaction number
  recorded in the history the cursor reads, or 0 for an empty history. It also works
  after the last row. After `minigraf_close(db)` it fails with API-018. A failed lookup
  can be retried while rows remain; if the lookup made at the end of the rows fails, that
  error is returned from then on, and the rows are not affected.
- `minigraf_tx_commit_with_version(tx, &has_version, &out)` is `minigraf_tx_commit` that
  also gives the number of the commit. When there was nothing to record, `has_version` is
  false and `out` is 0. A NULL output is API-017 and leaves the transaction open.
- An error leaves the outputs unchanged. After a failed commit, reads may already show
  the facts.
- Do not compare numbers across a reopen, between files or after the 64-bit counter runs
  out, or take one as proof of durability. See [comparison limits](https://github.com/project-minigraf/minigraf/blob/main/docs/DURABILITY.md#read-and-commit-versions).

### Incoming references

```c
MiniGrafIncomingRefs *minigraf_tx_incoming_refs(
    MiniGrafTx *tx, const char *target, int64_t max_links, int64_t max_records);
```

This typed lookup (core `353bd58b`, minigraf#925) reads committed data plus
this transaction's earlier staged assertions and retractions. It counts only
stored scalar Ref values: Keywords (even with the same spelling), UUID-looking
Strings, refs inside Sets and derived facts are excluded. Valid time is ignored,
including future and expired assertions. Source UUIDs are canonical lowercase;
link order is unspecified.

Both budgets are required and accept **0 through min(INT64_MAX, SIZE_MAX)**:
2^63-1 on 64-bit targets, **2^32-1 on 32-bit targets**. Zero means zero. No accepted value disables either limit. The largest accepted value does not reserve
memory proportional to the budget. `max_links` caps distinct `(source, attribute)`
pairs. `max_records` caps fact versions examined across storage layers, including
superseded versions, retractions and lookahead. The records count never exceeds
that cap. An unknown target returns a successful empty result even with `(0, 0)`. A
target with only historical records, such as retracted references, can still
hit a zero records limit.

Look up incoming references before staging any deletes. **Delete only if the
lookup completes.** If it hits a limit, retry with higher limits or stop. A
limit result contains no partial list and leaves earlier writes staged. Complete, exhausted and invalid-argument calls leave the
transaction usable. Lookup stages nothing, allocates no transaction number and
writes no WAL entry.

```c
MiniGrafTx *tx = minigraf_begin_write(db, NULL);
if (!tx) { fprintf(stderr, "%s\n", minigraf_last_error(db)); return 1; }
MiniGrafIncomingRefs *refs = minigraf_tx_incoming_refs(
    tx, "82958a33-8334-5ef8-ae38-de39ce3fab69", 1000, 10000);
if (!refs) {
    fprintf(stderr, "%s\n", minigraf_tx_last_error(tx));
} else if (minigraf_incoming_refs_kind(refs) == MINIGRAF_INCOMING_REFS_COMPLETE) {
    /* Only this branch has a complete list, including a successful empty list. */
    for (size_t i = 0; i < minigraf_incoming_refs_link_count(refs); i++) {
        printf("%s %s\n", minigraf_incoming_refs_source(refs, i),
               minigraf_incoming_refs_attribute(refs, i));
    }
    /* Any deletion would be staged here, after complete discovery. */
} else if (minigraf_incoming_refs_kind(refs) == MINIGRAF_INCOMING_REFS_EXHAUSTED) {
    printf("Exhausted %s after %zu records; retry or abandon\n",
           minigraf_incoming_refs_budget(refs) == MINIGRAF_INCOMING_REF_BUDGET_LINKS
               ? "links" : "records",
           minigraf_incoming_refs_records_examined(refs));
}
minigraf_tx_free(tx); /* this read-only example rolls back */
minigraf_incoming_refs_free(refs); /* also safe after commit, rollback or close */
```

The result owns its NUL-terminated source and attribute strings until one call to
`minigraf_incoming_refs_free`; never free them with `minigraf_string_free`. The
result remains readable after the transaction is committed, rolled back or freed,
or the database is closed. Freeing NULL does nothing. Accessors take a const
result pointer; NULL returns `MINIGRAF_INCOMING_REFS_INVALID` /
`MINIGRAF_INCOMING_REF_BUDGET_INVALID`, zero counts and NULL strings. Complete
results have `MINIGRAF_INCOMING_REF_BUDGET_NONE`.
Exhausted results have zero links and NULL strings. An out-of-range index returns
NULL. A complete result with zero links is success, distinct from a NULL result.

Failures return NULL and set `minigraf_tx_last_error(tx)`; a later successful call
clears it. A NULL transaction returns NULL without storing an error. Errors are checked in this order: a user function calling its own transaction
gets `INT-001` before locking or validation; a transaction that has ended
(including after `minigraf_close`) gets `API-018`; invalid arguments get `API-017`. Invalid arguments include NULL, invalid
UTF-8 or non-UUID targets, negative or unrepresentable budgets. An attribute with
an interior NUL gives `[INT-000] incoming-reference attribute contains NUL`, never
a truncated string. An unrecognized core result or budget, or a caught panic, gives `INT-000`.
Storage and lock failures are errors, not empty results. Calls on the same
transaction run one at a time across threads.

## Building from source

```bash
cargo build --release
# produces target/release/libminigraf.{so|dylib|dll}
```

Regenerate the header after changing the public API:
```bash
cbindgen --config cbindgen.toml --crate minigraf-c-shim --output include/minigraf.h
```

## Releases and recovery

Use the default-branch workflow for releases and retries. For `v3.*` it builds
and fast-forwards `main`; for `v2.*` it builds and fast-forwards `v2.x`. The
core dispatch supplies the full tag in `client_payload.version`. For a manual
retry, pass it as `version`. The workflow stops if the tag is unsupported,
the source branch is missing, or production is started from a different workflow branch.

Preparation converts the core dependency to an exact crates.io version, preserving
features, and checks the locked dependencies and enabled features before building. The
workflow builds all four archives from the same prepared commit and tests
each with a C program. The 3.x
source also requires the ETL/incoming-reference C smoke test with AddressSanitizer;
both lines run their own Rust tests, header check, quick start, and C API tests.
The macOS build checks the universal archive contains both architectures, then
runs the tests on the runner's architecture.

The workflow marks versions such as `v3.0.0-alpha` as prereleases. Find them by tag on the
[releases page](https://github.com/project-minigraf/minigraf-c/releases). Latest
points to the highest stable release, even when retrying an older patch. Archive names retain the full
version, for example
`minigraf-c-v3.0.0-alpha-linux-x86_64.tar.gz`.

Retry a failed release with the same version; never delete or move its tag. An
existing tag identifies the original tested commit and immutable GitHub Actions
artifacts and records. The workflow
requests 90-day retention; repository settings must allow it. A retry authenticates
those records and archives, compares existing assets byte for byte, uploads only
missing original archives, and
repairs prerelease/Latest metadata even when no upload is needed. Conflicting bytes,
missing or expired artifacts or records, legacy tags without those records, and unexpected drafts
stop recovery. Every successful retry downloads and tests the exact published version with
a C program. Publication or recovery failures are marked `release-broken`.

For a no-publish rehearsal, manually dispatch `release.yml` with `rehearsal=true`.
Run it from `main` and omit `source_alias`. For 3.x, use
`version=v3.0.0-alpha` and set `candidate` to the exact 40-character core
commit SHA. The workflow tests `main`. For 2.x, use `version=v2.0.12` (or the
2.x version you want to test) with no candidate. The workflow tests `v2.x`
against the published core dependency.

The summary records which commits defined the workflow, were checked out, and
were built. It also reports the source branch, core dependency version and
features, archive version and hashes, and test results. Both modes carry the
prepared commit in a Git bundle. Rehearsal does not change branches, tags,
releases, assets, the registry, or issues, and pushes no temporary refs.

## License

MIT OR Apache-2.0
