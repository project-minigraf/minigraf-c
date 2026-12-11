#ifndef UPDATE_TEST_H
#define UPDATE_TEST_H
#include "minigraf.h"
#include <stdio.h>
#include <string.h>

static int update_failures;
static int update_checks;
static int update_calls;
static const char *update_statement =
    "(update [:where [?e :task/status :draft]"
    " :retract [[?e $attr :draft]] :assert [[?e $attr $status]]"
    " :max-work $work :max-writes $writes])";
static const char *update_query =
    "(query [:find ?s :where [?e :task/status ?s] :order-by [?s]])";
static const char *update_bindings =
    "{\"attr\":{\"type\":\"keyword\",\"value\":\":task/status\"},"
    "\"status\":{\"type\":\"keyword\",\"value\":\":ready\"},\"work\":1000,\"writes\":6}";

static void update_check(int ok, const char *what) {
    update_checks++;
    if (!ok) { fprintf(stderr, "FAIL update: %s\n", what); update_failures++; }
}
static int update_code(MiniGrafTx *tx, const char *code) {
    const char *error = minigraf_tx_last_error(tx);
    return error != NULL && strncmp(error, code, strlen(code)) == 0;
}
static void update_error(MiniGrafTx *tx, const char *q, const char *bindings, const char *code) {
    char *result = minigraf_tx_execute_with(tx, q, bindings);
    update_check(result == NULL && update_code(tx, code), code);
    minigraf_string_free(result);
}
static void update_ok(MiniGrafTx *tx, const char *q, const char *bindings) {
    char *result = minigraf_tx_execute_with(tx, q, bindings);
    update_check(result != NULL && strcmp(result, "{\"ok\":true}") == 0, "update returns ok");
    update_check(minigraf_tx_last_error(tx) == NULL, "success clears error");
    minigraf_string_free(result);
}
static void update_rows(char *result, const char *expected) {
    char suffix[512];
    snprintf(suffix, sizeof suffix, "\"results\":%s,\"variables\":", expected);
    update_check(result != NULL && strstr(result, suffix) != NULL, "exact result rows");
    minigraf_string_free(result);
}
static int update_reenter(MiniGrafUdfContext *ctx, void *data, const char *value) {
    (void)ctx; (void)value;
    MiniGrafTx *tx = data;
    update_calls++;
    update_error(tx, "invalid", "invalid", "[INT-001]");
    char *result = minigraf_tx_execute(tx, NULL);
    update_check(result == NULL && update_code(tx, "[INT-001]"), "execute reentry before decoding");
    minigraf_string_free(result);
    MiniGrafIncomingRefs *refs = minigraf_tx_incoming_refs(tx, NULL, -1, -1);
    update_check(refs == NULL && update_code(tx, "[INT-001]"), "incoming reentry");
    minigraf_incoming_refs_free(refs);
    update_check(minigraf_tx_commit(tx) == -1 && update_code(tx, "[INT-001]"), "commit reentry");
    update_check(minigraf_tx_rollback(tx) == -1 && update_code(tx, "[INT-001]"), "rollback reentry");
    return 1;
}
static int update_test(const char *dir) {
    char path[4096];
    snprintf(path, sizeof path, "%s/update.graph", dir);
    MiniGrafDb *db = minigraf_open(path);
    update_check(db != NULL, "open file");
    MiniGrafTx *tx = minigraf_begin_write(db, "{\"chunk_facts\":4}");
    update_check(tx != NULL, "begin");
    update_check(minigraf_register_predicate(db, "update-reentry?", update_reenter, tx, NULL) == 0, "register");
    char *result = minigraf_tx_execute(tx,
        "(transact [[:a :task/status :draft] [:b :task/status :draft] [:c :task/status :draft]])");
    update_check(result != NULL && strcmp(result, "{\"ok\":true}") == 0, "stage drafts");
    minigraf_string_free(result);
    result = minigraf_tx_execute(tx,
        "(update [:where [?e :task/status :draft] :assert [[?e :seen true]] :max-work 1000 :max-writes 3])");
    update_check(result != NULL && strcmp(result, "{\"ok\":true}") == 0, "literal update");
    minigraf_string_free(result);
    const char *bad_bindings[] = {
        "{\"attr\":{\"type\":\"keyword\",\"value\":\":task/status\"},\"status\":{\"type\":\"keyword\",\"value\":\":ready\"},\"work\":0,\"writes\":6}",
        "{\"attr\":{\"type\":\"keyword\",\"value\":\":task/status\"},\"status\":{\"type\":\"keyword\",\"value\":\":ready\"},\"work\":1000,\"writes\":1}"
    };
    const char *codes[] = {"[QRY-016]", "[QRY-017]"};
    for (int i = 0; i < 2; i++) {
        update_error(tx, update_statement, bad_bindings[i], codes[i]);
        update_rows(minigraf_tx_execute_with(tx, update_query, NULL), "[[\":draft\"],[\":draft\"],[\":draft\"]]");
    }
    update_error(tx, update_statement, NULL, "[API-022]");
    update_error(tx, NULL, NULL, "[API-017]");
    const char invalid[] = {(char)0xff, 0};
    update_error(tx, invalid, NULL, "[API-017]");
    update_error(tx, update_query, invalid, "[API-017]");
    update_error(tx, update_query, "{", "[API-017]");
    update_ok(tx, update_statement, update_bindings);
    update_rows(minigraf_tx_execute_with(tx,
        "(query [:find ?s :where [?e :task/status $status] [?e :task/status ?s] [(keyword? ?s)]])",
        update_bindings), "[[\":ready\"],[\":ready\"],[\":ready\"]]");
    const char *reentry = "(query [:find ?s :where [:a :task/status ?s] [(update-reentry? ?s)]])";
    update_rows(minigraf_tx_execute(tx, reentry), "[[\":ready\"]]");
    update_rows(minigraf_tx_execute_with(tx, reentry, NULL), "[[\":ready\"]]");
    update_check(update_calls == 2, "both query paths call UDF");
    update_error(tx, "(update [:where [?e :task/status ?s] [(update-reentry? ?s)] :assert [[?e :x 1]] :max-work 100 :max-writes 10])", NULL, "[QRY-019]");
    update_check(update_calls == 2, "update never calls UDF");
    update_ok(tx, "(update [:where [:a :task/status ?s] :assert [[:a :text $text] [:a :ref $ref] [:a :set $set]] :max-work 1000 :max-writes 3])",
        "{\"text\":\"\\\" ]) (transact [[:injected :x 1]])\",\"ref\":{\"type\":\"ref\",\"value\":\"82958a33-8334-5ef8-ae38-de39ce3fab69\"},\"set\":{\"type\":\"set\",\"value\":[1,\"x\"]}}");
    update_rows(minigraf_tx_execute_with(tx, "(query [:find ?r :where [:a :ref ?r] [(ref? ?r)]])", NULL),
        "[[\"82958a33-8334-5ef8-ae38-de39ce3fab69\"]]");
    update_rows(minigraf_tx_execute_with(tx, "(query [:find ?s :where [:a :set ?s]])", NULL), "[[[\"x\",1]]]");
    update_rows(minigraf_tx_execute_with(tx, "(query [:find ?seen :where [:a :text $text] [:a :seen ?seen]])",
        "{\"text\":\"\\\" ]) (transact [[:injected :x 1]])\"}"), "[[true]]");
    update_check(minigraf_tx_commit(tx) == 0, "commit");
    update_error(tx, "invalid", "invalid", "[API-018]");
    minigraf_tx_free(tx);
    minigraf_close(db);
    db = minigraf_open(path);
    update_rows(minigraf_execute(db, update_query), "[[\":ready\"],[\":ready\"],[\":ready\"]]");
    tx = minigraf_begin_write(db, NULL);
    update_ok(tx, "(update [:where [?e :task/status :ready] :retract [[?e :task/status :ready]] :max-work 1000 :max-writes 3])", NULL);
    update_rows(minigraf_tx_execute_with(tx, update_query, NULL), "[]");
    update_check(minigraf_tx_rollback(tx) == 0, "rollback");
    update_error(tx, NULL, "{", "[API-018]");
    minigraf_tx_free(tx);
    update_rows(minigraf_execute(db, update_query), "[[\":ready\"],[\":ready\"],[\":ready\"]]");
    tx = minigraf_begin_write(db, NULL);
    minigraf_close(db);
    update_error(tx, invalid, invalid, "[API-018]");
    minigraf_tx_free(tx);
    update_check(minigraf_tx_execute_with(NULL, NULL, NULL) == NULL, "NULL transaction");
    printf("update: %d checks, %d failures\n", update_checks, update_failures);
    return update_failures;
}
#endif
