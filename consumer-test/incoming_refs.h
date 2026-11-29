/* Shared by the compiled C smoke test and the packaged-library consumer test. */
#ifndef INCOMING_REFS_TEST_H
#define INCOMING_REFS_TEST_H
#include "minigraf.h"
#include <stdio.h>
#include <stdint.h>
#include <string.h>

#define INCOMING_TARGET "82958a33-8334-5ef8-ae38-de39ce3fab69"
#define INCOMING_SOURCE "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
static int incoming_failures;
static void incoming_check(int ok, const char *what) {
    if (!ok) {
        fprintf(stderr, "FAIL incoming refs: %s\n", what);
        incoming_failures++;
    }
}
static int incoming_error(MiniGrafTx *tx, const char *code) {
    const char *error = minigraf_tx_last_error(tx);
    return error != NULL && strncmp(error, code, strlen(code)) == 0;
}
static void incoming_statement(MiniGrafTx *tx, const char *statement) {
    char *r = minigraf_tx_execute(tx, statement);
    incoming_check(r != NULL, "transaction statement succeeds");
    minigraf_string_free(r);
}
static void incoming_complete(MiniGrafIncomingRefs *r, size_t count) {
    incoming_check(r != NULL, "non-NULL result");
    incoming_check(minigraf_incoming_refs_kind(r) == MINIGRAF_INCOMING_REFS_COMPLETE, "complete outcome");
    incoming_check(minigraf_incoming_refs_budget(r) == MINIGRAF_INCOMING_REF_BUDGET_NONE, "complete has no budget");
    incoming_check(minigraf_incoming_refs_link_count(r) == count, "complete link count");
    int edge = 0, other = 0;
    for (size_t i = 0; i < minigraf_incoming_refs_link_count(r); i++) {
        const char *source = minigraf_incoming_refs_source(r, i);
        const char *attribute = minigraf_incoming_refs_attribute(r, i);
        incoming_check(source != NULL && strcmp(source, INCOMING_SOURCE) == 0, "canonical source");
        incoming_check(attribute != NULL, "attribute string");
        if (attribute) {
            edge += strcmp(attribute, ":edge") == 0;
            other += strcmp(attribute, ":other") == 0;
        }
    }
    if (count == 2) incoming_check(edge == 1 && other == 1, "unordered attribute set");
    if (count == 1) incoming_check(other == 1, "staged retraction hides edge");
    incoming_check(minigraf_incoming_refs_source(r, count) == NULL, "source past end");
    incoming_check(minigraf_incoming_refs_attribute(r, SIZE_MAX) == NULL, "attribute past end");
}
static int incoming_calls_tx(MiniGrafUdfContext *ctx, void *data, const char *value) {
    (void)ctx; (void)value;
    MiniGrafTx *tx = data;
    MiniGrafIncomingRefs *r = minigraf_tx_incoming_refs(tx, INCOMING_TARGET, 2, 100);
    int ok = r == NULL && incoming_error(tx, "[INT-001]");
    minigraf_incoming_refs_free(r);
    r = minigraf_tx_incoming_refs(tx, "invalid", -1, -1);
    ok = ok && r == NULL && incoming_error(tx, "[INT-001]");
    minigraf_incoming_refs_free(r);
    r = minigraf_tx_incoming_refs(tx, NULL, -1, -1);
    ok = ok && r == NULL && incoming_error(tx, "[INT-001]");
    minigraf_incoming_refs_free(r);
    incoming_check(ok, "reentry wins over validation without deadlock");
    return ok;
}
static void incoming_fixture(MiniGrafTx *tx) {
    incoming_statement(tx,
        "(transact [[#uuid \"" INCOMING_SOURCE "\" :edge #uuid \"" INCOMING_TARGET "\"]"
        " [#uuid \"" INCOMING_SOURCE "\" :other #uuid \"" INCOMING_TARGET "\"]"
        " [:alias :edge :target] [:text :edge \"" INCOMING_TARGET "\"]"
        " [:set :edge #{#uuid \"" INCOMING_TARGET "\"}]])");
}
static int incoming_refs_test(const char *dir) {
    incoming_failures = 0;
    incoming_check(minigraf_tx_incoming_refs(NULL, NULL, -1, -1) == NULL, "NULL transaction");
    incoming_check(minigraf_incoming_refs_kind(NULL) == MINIGRAF_INCOMING_REFS_INVALID, "NULL kind");
    incoming_check(minigraf_incoming_refs_budget(NULL) == MINIGRAF_INCOMING_REF_BUDGET_INVALID, "NULL budget");
    incoming_check(minigraf_incoming_refs_records_examined(NULL) == 0, "NULL examined count");
    incoming_check(minigraf_incoming_refs_link_count(NULL) == 0, "NULL link count");
    incoming_check(minigraf_incoming_refs_source(NULL, 0) == NULL, "NULL source");
    incoming_check(minigraf_incoming_refs_attribute(NULL, 0) == NULL, "NULL attribute");
    minigraf_incoming_refs_free(NULL);

    MiniGrafDb *db = minigraf_open_in_memory();
    MiniGrafTx *tx = minigraf_begin_write(db, NULL);
    incoming_check(tx != NULL, "begin in memory");
    MiniGrafIncomingRefs *r = minigraf_tx_incoming_refs(tx, INCOMING_TARGET, 0, 0);
    incoming_complete(r, 0);
    incoming_check(minigraf_incoming_refs_records_examined(r) == 0, "unknown target costs zero records");
    minigraf_incoming_refs_free(r);
    incoming_fixture(tx);
    r = minigraf_tx_incoming_refs(tx, INCOMING_TARGET, 1, 100);
    incoming_check(r != NULL && minigraf_incoming_refs_kind(r) == MINIGRAF_INCOMING_REFS_EXHAUSTED, "links exhausted");
    incoming_check(minigraf_incoming_refs_budget(r) == MINIGRAF_INCOMING_REF_BUDGET_LINKS, "typed links budget");
    incoming_check(minigraf_incoming_refs_records_examined(r) <= 100, "record bound");
    incoming_check(minigraf_incoming_refs_link_count(r) == 0, "no partial links");
    incoming_check(minigraf_incoming_refs_source(r, 0) == NULL, "exhausted source");
    incoming_check(minigraf_incoming_refs_attribute(r, 0) == NULL, "exhausted attribute");
    minigraf_incoming_refs_free(r);
    r = minigraf_tx_incoming_refs(tx, INCOMING_TARGET, 2, 0);
    incoming_check(r != NULL && minigraf_incoming_refs_kind(r) == MINIGRAF_INCOMING_REFS_EXHAUSTED, "records exhausted");
    incoming_check(minigraf_incoming_refs_budget(r) == MINIGRAF_INCOMING_REF_BUDGET_RECORDS, "typed records budget");
    incoming_check(minigraf_incoming_refs_records_examined(r) == 0, "zero record bound");
    incoming_check(minigraf_incoming_refs_link_count(r) == 0, "records exhaustion has no links");
    minigraf_incoming_refs_free(r);

    r = minigraf_tx_incoming_refs(tx, "invalid", 2, 100);
    incoming_check(r == NULL && incoming_error(tx, "[API-017]"), "invalid UUID");
    minigraf_incoming_refs_free(r);
    r = minigraf_tx_incoming_refs(tx, INCOMING_TARGET, -1, 100);
    incoming_check(r == NULL && incoming_error(tx, "[API-017]"), "negative budget");
    minigraf_incoming_refs_free(r);
    const char invalid_utf8[] = {(char)0xff, 0};
    r = minigraf_tx_incoming_refs(tx, invalid_utf8, 2, 100);
    incoming_check(r == NULL && incoming_error(tx, "[API-017]"), "invalid UTF-8");
    minigraf_incoming_refs_free(r);
    r = minigraf_tx_incoming_refs(tx, NULL, 2, 100);
    incoming_check(r == NULL && incoming_error(tx, "[API-017]"), "NULL target");
    minigraf_incoming_refs_free(r);
    int64_t limit = sizeof(size_t) < sizeof(int64_t) ? (int64_t)SIZE_MAX : INT64_MAX;
    r = minigraf_tx_incoming_refs(tx, "82958A33-8334-5EF8-AE38-DE39CE3FAB69", limit, limit);
    incoming_complete(r, 2); /* retry; Keyword, String and Set do not add links */
    incoming_check(minigraf_tx_last_error(tx) == NULL, "successful retry clears error");
    incoming_check(minigraf_register_predicate(db, "incoming-calls-tx?", incoming_calls_tx, tx, NULL) == 0,
                   "register reentrant function");
    char *rows = minigraf_tx_execute(tx, "(query [:find ?v :where [?e :edge ?v] [(incoming-calls-tx? ?v)]])");
    incoming_check(rows != NULL && strstr(rows, "\"results\":[]") == NULL, "reentry callback ran");
    minigraf_string_free(rows);
    incoming_check(minigraf_tx_rollback(tx) == 0, "rollback after lookups");
    incoming_check(minigraf_tx_incoming_refs(tx, "invalid", -1, -1) == NULL && incoming_error(tx, "[API-018]"),
                   "finished before validation");
    minigraf_tx_free(tx);
    incoming_complete(r, 2); /* owned strings survive rollback and free */
    minigraf_incoming_refs_free(r);
    tx = minigraf_begin_write(db, NULL);
    r = minigraf_tx_incoming_refs(tx, INCOMING_TARGET, 0, 0);
    incoming_complete(r, 0);
    minigraf_incoming_refs_free(r);
    minigraf_close(db);
    incoming_check(minigraf_tx_incoming_refs(tx, NULL, -1, -1) == NULL && incoming_error(tx, "[API-018]"),
                   "close finishes lookup handle");
    minigraf_tx_free(tx);

    char path[4096];
    snprintf(path, sizeof path, "%s/incoming.graph", dir);
    db = minigraf_open(path);
    tx = minigraf_begin_write(db, NULL);
    incoming_fixture(tx);
    r = minigraf_tx_incoming_refs(tx, INCOMING_TARGET, 2, 100);
    incoming_complete(r, 2); /* exact links cap */
    incoming_check(minigraf_tx_commit(tx) == 0, "commit staged links");
    incoming_check(minigraf_tx_incoming_refs(tx, INCOMING_TARGET, 2, 100) == NULL && incoming_error(tx, "[API-018]"),
                   "committed handle is finished");
    minigraf_tx_free(tx);
    minigraf_close(db);
    incoming_complete(r, 2); /* owned result survives commit, free and close */
    minigraf_incoming_refs_free(r);
    db = minigraf_open(path);
    tx = minigraf_begin_write(db, NULL);
    r = minigraf_tx_incoming_refs(tx, INCOMING_TARGET, 2, 100);
    incoming_complete(r, 2);
    minigraf_incoming_refs_free(r);
    incoming_statement(tx, "(retract [[#uuid \"" INCOMING_SOURCE "\" :edge #uuid \"" INCOMING_TARGET "\"]])");
    r = minigraf_tx_incoming_refs(tx, INCOMING_TARGET, 2, 100);
    incoming_complete(r, 1);
    minigraf_incoming_refs_free(r);
    incoming_check(minigraf_tx_rollback(tx) == 0, "rollback staged retraction");
    minigraf_tx_free(tx);
    tx = minigraf_begin_write(db, NULL);
    r = minigraf_tx_incoming_refs(tx, INCOMING_TARGET, 2, 100);
    incoming_complete(r, 2);
    minigraf_incoming_refs_free(r);
    minigraf_tx_free(tx);
    uint64_t count = 0;
    incoming_check(minigraf_current_tx_count(db, &count) == 0 && count == 1, "lookups allocate no transaction number");
    minigraf_close(db);
    return incoming_failures;
}
#endif
