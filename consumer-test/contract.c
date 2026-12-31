/* The consumer contract every binding checks (spec §4): in memory, file-backed
 * across a reopen, and the error path for invalid Datalog.
 * Usage: contract <empty directory for the database file> */
#include "minigraf.h"
#include "incoming_refs.h"
#include "update.h"
#include "version.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static int failures = 0;

static void check(int ok, const char *what) {
    printf("%s: %s\n", ok ? "ok" : "FAIL", what);
    if (!ok) failures++;
}

/* Runs a query and reports whether its JSON result contains `want`. */
static int query_has_q(MiniGrafDb *db, const char *query, const char *want) {
    char *r = minigraf_execute(db, query);
    int found = r != NULL && strstr(r, want) != NULL;
    if (r) printf("  %s\n", r);
    minigraf_string_free(r);
    return found;
}

static int query_has(MiniGrafDb *db, const char *want) {
    return query_has_q(db, "(query [:find ?n :where [?e :name ?n]])", want);
}

/* adult?: 1 for an integer of at least 18, 0 for a smaller one; any other
 * value fails the call. */
static int adult(MiniGrafUdfContext *ctx, void *user_data, const char *value_json) {
    (void)user_data;
    long long n;
    if (sscanf(value_json, "{\"type\":\"integer\",\"value\":%lld}", &n) != 1) {
        minigraf_udf_error(ctx, "not an integer");
        return -1;
    }
    return n >= 18;
}

/* product: the product of a group's integers. */
static int destroyed = 0;
static void count_destroy(void *user_data) { (void)user_data; destroyed++; }
static void *product_new(MiniGrafUdfContext *ctx, void *user_data) {
    (void)ctx; (void)user_data;
    long long *acc = malloc(sizeof *acc);
    if (acc) *acc = 1;
    return acc;
}
static int product_step(MiniGrafUdfContext *ctx, void *acc, const char *value_json) {
    long long n;
    if (sscanf(value_json, "{\"type\":\"integer\",\"value\":%lld}", &n) != 1) {
        minigraf_udf_error(ctx, "not an integer");
        return -1;
    }
    *(long long *)acc *= n;
    return 0;
}
static int product_finish(MiniGrafUdfContext *ctx, void *acc, int64_t count) {
    (void)count;
    char json[64];
    snprintf(json, sizeof json, "{\"type\":\"integer\",\"value\":%lld}", *(long long *)acc);
    minigraf_udf_result(ctx, json);
    return 0;
}

static int transact(MiniGrafDb *db, const char *datalog) {
    char *r = minigraf_execute(db, datalog);
    int ok = r != NULL && strstr(r, "\"transacted\"") != NULL;
    minigraf_string_free(r);
    return ok;
}

int main(int argc, char **argv) {
    if (argc != 2) {
        fprintf(stderr, "usage: %s <dir>\n", argv[0]);
        return 2;
    }

    MiniGrafDb *mem = minigraf_open_in_memory();
    check(mem != NULL, "open in memory");
    check(transact(mem, "(transact [[:alice :name \"Alice\"]])"), "transact in memory");
    check(query_has(mem, "[[\"Alice\"]]"), "query in memory returns [[\"Alice\"]]");

    char *bad = minigraf_execute(mem, "(query [:find");
    check(bad == NULL, "invalid Datalog returns NULL");
    const char *err = minigraf_last_error(mem);
    check(err != NULL && err[0] != '\0', "invalid Datalog sets minigraf_last_error");
    if (err) printf("  %s\n", err);
    minigraf_string_free(bad);

    check(transact(mem, "(transact [[:bob :name \"Bob\"]])"), "transact Bob");
    MiniGrafPrepared *pq = minigraf_prepare(mem, "(query [:find ?n :where [?e :name $name] [?e :name ?n]])");
    check(pq != NULL, "prepare");
    char *a = minigraf_prepared_execute(pq, "{\"name\": \"Alice\"}");
    check(a != NULL && strstr(a, "[[\"Alice\"]]") != NULL, "prepared query finds Alice");
    char *b = minigraf_prepared_execute(pq, "{\"name\": \"Bob\"}");
    check(b != NULL && strstr(b, "[[\"Bob\"]]") != NULL, "prepared query finds Bob");
    char *t = minigraf_prepared_execute(pq, "{\"name\": {\"type\": \"string\", \"value\": \"Alice\"}}");
    check(t != NULL && strstr(t, "[[\"Alice\"]]") != NULL, "prepared query takes a typed value");
    minigraf_string_free(a);
    minigraf_string_free(b);
    minigraf_string_free(t);

    check(transact(mem, "(transact [[:alice :tags #{1 \"x\"}]])"), "transact a set");
    check(query_has_q(mem, "(query [:find ?t :where [?e :tags ?t]])", "[[[\"x\",1]]]"),
          "a set value comes back as an array");
    MiniGrafPrepared *member = minigraf_prepare(mem, "(query [:find ?t :where [?e :tags ?t] [(in? 1 $s)]])");
    char *m = minigraf_prepared_execute(member, "{\"s\": {\"type\": \"set\", \"value\": [1, 2]}}");
    check(m != NULL && strstr(m, "[[[\"x\",1]]]") != NULL, "a set binds");
    minigraf_string_free(m);
    minigraf_prepared_free(member);

    check(transact(mem, "(transact [[:p :age 30] [:q :age 12] [:r :age 2]])"), "transact ages");
    check(minigraf_register_predicate(mem, "adult?", adult, NULL, count_destroy) == 0,
          "register a predicate");
    check(query_has_q(mem, "(query [:find ?a :where [?e :age ?a] [(adult? ?a)]])", "[[30]]"),
          "a predicate filters rows");
    check(minigraf_register_aggregate(mem, "product", product_new, product_step, product_finish,
                                      free, NULL, count_destroy) == 0,
          "register an aggregate");
    check(query_has_q(mem, "(query [:find (product ?a) :where [?e :age ?a]])", "[[720]]"),
          "an aggregate in :find");
    check(transact(mem, "(transact [[:s :age \"old\"]])"), "transact a string age");
    char *failed = minigraf_execute(mem, "(query [:find ?a :where [?e :age ?a] [(adult? ?a)]])");
    const char *udf_err = minigraf_last_error(mem);
    check(failed == NULL && udf_err != NULL && strstr(udf_err, "QRY-014") != NULL
              && strstr(udf_err, "not an integer") != NULL,
          "a failing call is QRY-014");
    if (udf_err) printf("  %s\n", udf_err);
    minigraf_string_free(failed);

    minigraf_close(mem);
    minigraf_prepared_free(pq);
    check(destroyed == 2, "close runs each function's destroy");

    char path[4096];
    snprintf(path, sizeof path, "%s/test.graph", argv[1]);
    MiniGrafDb *db = minigraf_open(path);
    check(db != NULL, "open file-backed");
    check(transact(db, "(transact [[:bob :name \"Bob\"]])"), "transact file-backed");
    check(minigraf_checkpoint(db) == 0, "checkpoint");
    minigraf_close(db);

    MiniGrafDb *again = minigraf_open(path);
    check(again != NULL, "reopen file-backed");
    check(query_has(again, "[[\"Bob\"]]"), "query after reopen returns [[\"Bob\"]]");
    minigraf_close(again);

    /* minigraf#872: the override list, the new open options and a prepared setter. */
    char *defaults = minigraf_overridable_defaults();
    check(defaults != NULL
              && strcmp(defaults, "[\"max_derived_facts\",\"max_results\",\"max_iterations\"]") == 0,
          "the default override list comes from core");
    minigraf_string_free(defaults);
    char opath[4096];
    snprintf(opath, sizeof opath, "%s/overrides.graph", argv[1]);
    char *open_err = NULL;
    MiniGrafDb *limited = minigraf_open_with_options(
        opath, "{\"allow_overrides\": [], \"transaction_chunk_facts\": 2, \"max_iterations\": 1000}",
        &open_err);
    check(limited != NULL, "open with allow_overrides, transaction_chunk_facts, max_iterations");
    minigraf_string_free(open_err);
    check(transact(limited, "(transact [[:a :edge :b] [:b :edge :c] [:c :edge :d]])"), "transact edges");
    check(query_has_q(limited, "(rule [(reach ?x ?y) [?x :edge ?y]])", "\"ok\""), "rule");
    check(query_has_q(limited, "(rule [(reach ?x ?y) [?x :edge ?z] (reach ?z ?y)])", "\"ok\""),
          "recursive rule");
    char *refused = minigraf_execute(limited, "(query [:find ?x ?y :where (reach ?x ?y) :max-derived-facts 10])");
    const char *refused_err = minigraf_last_error(limited);
    check(refused == NULL && refused_err != NULL && strncmp(refused_err, "[API-025]", 9) == 0,
          "an empty override list refuses :max-derived-facts");
    minigraf_string_free(refused);
    MiniGrafPrepared *reach = minigraf_prepare(limited, "(query [:find ?x ?y :where (reach ?x ?y)])");
    MiniGrafPrepared *derived = minigraf_prepared_with_max_iterations(reach, 1);
    check(derived != NULL, "minigraf_prepared_with_max_iterations");
    char *over = minigraf_prepared_execute(derived, NULL);
    const char *over_err = minigraf_prepared_last_error(derived);
    check(over == NULL && over_err != NULL && strncmp(over_err, "[INT-020]", 9) == 0,
          "the derived query has its own limit");
    minigraf_string_free(over);
    char *still = minigraf_prepared_execute(reach, NULL);
    check(still != NULL && strstr(still, "\"results\":[[") != NULL, "the receiver is unchanged");
    minigraf_string_free(still);
    minigraf_prepared_free(reach);
    minigraf_close(limited);
    char *closed = minigraf_prepared_execute(derived, NULL);
    const char *closed_err = minigraf_prepared_last_error(derived);
    check(closed == NULL && closed_err != NULL && strncmp(closed_err, "[API-018]", 9) == 0,
          "a derived query is closed with its database");
    minigraf_prepared_free(derived);

    /* minigraf#824: write transactions through the built library. */
    char tpath[4096];
    snprintf(tpath, sizeof tpath, "%s/tx.graph", argv[1]);
    MiniGrafDb *tdb = minigraf_open(tpath);
    check(tdb != NULL && transact(tdb, "(transact [[:alice :name \"Alice\"]])"), "open and transact");
    MiniGrafTx *tx = minigraf_begin_write(tdb, "{\"chunk_facts\": 1000}");
    check(tx != NULL, "minigraf_begin_write");
    char *staged = minigraf_tx_execute(tx, "(transact [[:bob :name \"Bob\"]])");
    check(staged != NULL && strstr(staged, "\"ok\"") != NULL, "a staged write returns ok");
    minigraf_string_free(staged);
    char *own = minigraf_tx_execute(tx, "(query [:find ?n :where [?e :name ?n]])");
    check(own != NULL && strstr(own, "Bob") != NULL, "the transaction reads its own write");
    minigraf_string_free(own);
    check(minigraf_tx_commit(tx) == 0, "minigraf_tx_commit");
    char *after = minigraf_tx_execute(tx, "(query [:find ?n :where [?e :name ?n]])");
    const char *after_err = minigraf_tx_last_error(tx);
    check(after == NULL && after_err != NULL && strncmp(after_err, "[API-018]", 9) == 0,
          "a finished transaction is API-018");
    minigraf_string_free(after);
    minigraf_tx_free(tx);
    MiniGrafTx *rb = minigraf_begin_write(tdb, NULL);
    char *carol = minigraf_tx_execute(rb, "(transact [[:carol :name \"Carol\"]])");
    minigraf_string_free(carol);
    check(minigraf_tx_rollback(rb) == 0, "minigraf_tx_rollback");
    minigraf_tx_free(rb);
    check(!query_has(tdb, "Carol"), "the rollback discards");
    minigraf_close(tdb);
    tdb = minigraf_open(tpath);
    check(tdb != NULL && query_has(tdb, "Bob"), "the commit survives reopen");
    minigraf_close(tdb);

    failures += incoming_refs_test(argv[1]);
    failures += update_test(argv[1]);
    failures += version_test(argv[1]);

    if (failures) fprintf(stderr, "%d check(s) failed\n", failures);
    return failures ? 1 : 0;
}
