#ifndef VERSION_TEST_H
#define VERSION_TEST_H
#include "minigraf.h"
#include <stdio.h>
#include <string.h>

static int version_failures;
static int version_checks;
static int version_calls;

static void version_check(int ok, const char *what) {
    version_checks++;
    if (!ok) { fprintf(stderr, "FAIL version: %s\n", what); version_failures++; }
}
static int version_starts(const char *text, const char *prefix) {
    return text != NULL && strncmp(text, prefix, strlen(prefix)) == 0;
}
static void version_is(MiniGrafCursor *cursor, uint64_t expected, const char *what) {
    uint64_t out = 77;
    version_check(minigraf_cursor_snapshot_version(cursor, &out) == 0 && out == expected, what);
}
static void version_fails(MiniGrafCursor *cursor, const char *error, const char *what) {
    uint64_t out = 77;
    version_check(minigraf_cursor_snapshot_version(cursor, &out) == -1 && out == 77 &&
                  version_starts(minigraf_cursor_last_error(cursor), error), what);
}
static void version_stage(MiniGrafTx *tx, const char *datalog) {
    char *result = minigraf_tx_execute(tx, datalog);
    version_check(result != NULL, datalog);
    minigraf_string_free(result);
}
static int version_reenter(MiniGrafUdfContext *ctx, void *data, const char *value) {
    (void)ctx; (void)value;
    version_calls++;
    version_fails(*(MiniGrafCursor **)data, "the cursor is already reading a batch", "cursor reentry");
    return 1;
}
static int version_test(const char *dir) {
    const char *numbers = "(query [:find ?n :where [?e :n ?n]])";
    MiniGrafDb *db = minigraf_open_in_memory();
    MiniGrafCursor *empty = minigraf_query(db, numbers);
    version_is(empty, 0, "empty history");
    minigraf_cursor_free(empty);

    MiniGrafCursor *reentered = NULL;
    version_check(minigraf_register_predicate(db, "version-reentry?", version_reenter,
                                              &reentered, NULL) == 0, "register");
    MiniGrafTx *tx = minigraf_begin_write(db, NULL);
    version_stage(tx, "(transact [[:a :n 1]])");
    bool has = false;
    uint64_t committed = 77;
    version_check(minigraf_tx_commit_with_version(tx, NULL, &committed) == -1 &&
                  version_starts(minigraf_tx_last_error(tx), "[API-017]"), "NULL output");
    version_check(minigraf_tx_commit_with_version(tx, &has, &committed) == 0 && has &&
                  committed == 1, "commit number");
    version_check(minigraf_tx_commit_with_version(tx, &has, &committed) == -1 &&
                  version_starts(minigraf_tx_last_error(tx), "[API-018]"), "finished");
    minigraf_tx_free(tx);

    MiniGrafCursor *cursor = minigraf_query(db, numbers);
    tx = minigraf_begin_write(db, NULL);
    version_stage(tx, "(transact [[:b :n 2]])");
    version_check(minigraf_tx_commit_with_version(tx, &has, &committed) == 0 && has &&
                  committed == 2, "second commit number");
    minigraf_tx_free(tx);
    version_is(cursor, 1, "before a batch");
    char *rows = minigraf_cursor_next_batch(cursor, 10);
    version_check(rows != NULL && strcmp(rows, "[[1]]") == 0, "one row");
    minigraf_string_free(rows);
    version_check(minigraf_cursor_next_batch(cursor, 10) == NULL &&
                  minigraf_cursor_last_error(cursor) == NULL, "the end is not an error");
    version_is(cursor, 1, "after the end");

    tx = minigraf_begin_write(db, NULL);
    version_stage(tx, numbers);
    version_check(minigraf_tx_commit_with_version(tx, &has, &committed) == 0 && !has &&
                  committed == 0, "nothing to record");
    minigraf_tx_free(tx);

    reentered = minigraf_query(db, "(query [:find ?n :where [?e :n ?n] [(version-reentry? ?n)]])");
    rows = minigraf_cursor_next_batch(reentered, 10);
    version_check(rows != NULL && version_calls == 2 &&
                  minigraf_cursor_last_error(reentered) == NULL, "batch survives reentry");
    minigraf_string_free(rows);
    version_is(reentered, 2, "after reentry");
    minigraf_cursor_free(reentered);
    minigraf_close(db);
    version_fails(cursor, "[API-018]", "database closed");
    minigraf_cursor_free(cursor);

    char path[4096];
    snprintf(path, sizeof path, "%s/version.graph", dir);
    MiniGrafLogWriter *writer = minigraf_log_writer_create(path, NULL, NULL);
    version_check(writer != NULL && minigraf_log_writer_append(writer,
        "{\"entity\":\"82958a33-8334-5ef8-ae38-de39ce3fab69\",\"attribute\":\":n\","
        "\"value\":{\"type\":\"integer\",\"value\":1},\"tx_count\":18446744073709551614,"
        "\"tx_id\":1,\"valid_from\":0,\"valid_to\":9223372036854775807,\"asserted\":true}") == 0,
        "write a late transaction");
    version_check(minigraf_log_writer_finish(writer) == 0, "finish");
    minigraf_log_writer_free(writer);
    db = minigraf_open(path);
    cursor = minigraf_query(db, numbers);
    version_is(cursor, UINT64_MAX - 1, "past the signed range");
    minigraf_cursor_free(cursor);
    tx = minigraf_begin_write(db, NULL);
    version_stage(tx, "(transact [[:b :n 2]])");
    version_check(minigraf_tx_commit_with_version(tx, &has, &committed) == 0 && has &&
                  committed == UINT64_MAX, "the largest number");
    minigraf_tx_free(tx);
    minigraf_close(db);
    printf("version: %d checks, %d failures\n", version_checks, version_failures);
    return version_failures;
}
#endif
