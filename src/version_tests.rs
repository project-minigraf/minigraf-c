use super::*;

const NUMBERS: &CStr = c"(query [:find ?n :where [?e :n ?n]])";

fn text(s: *const c_char) -> String {
    assert!(!s.is_null(), "expected text");
    unsafe { CStr::from_ptr(s) }.to_str().expect("utf8").into()
}

fn put(db: *mut MiniGrafDb, n: i64) {
    let q = CString::new(format!("(transact [[:e{n} :n {n}]])")).expect("cstring");
    let result = minigraf_execute(db, q.as_ptr());
    assert!(!result.is_null(), "transact");
    minigraf_string_free(result);
}

fn stage(tx: *mut MiniGrafTx, datalog: &CStr) {
    let result = minigraf_tx_execute(tx, datalog.as_ptr());
    assert!(!result.is_null(), "stage");
    minigraf_string_free(result);
}

fn version(cursor: *mut MiniGrafCursor) -> u64 {
    let mut out = 77;
    assert_eq!(minigraf_cursor_snapshot_version(cursor, &mut out), 0);
    assert!(minigraf_cursor_last_error(cursor).is_null());
    out
}

fn no_version(cursor: *mut MiniGrafCursor) -> String {
    let mut out = 77;
    assert_eq!(minigraf_cursor_snapshot_version(cursor, &mut out), -1);
    assert_eq!(out, 77, "an error leaves the output alone");
    text(minigraf_cursor_last_error(cursor))
}

fn commit(tx: *mut MiniGrafTx) -> Option<u64> {
    let (mut has, mut out) = (false, 77);
    assert_eq!(minigraf_tx_commit_with_version(tx, &mut has, &mut out), 0);
    assert!(minigraf_tx_last_error(tx).is_null());
    if !has {
        assert_eq!(out, 0);
    }
    has.then_some(out)
}

fn no_commit(tx: *mut MiniGrafTx) -> String {
    let (mut has, mut out) = (true, 77);
    assert_eq!(minigraf_tx_commit_with_version(tx, &mut has, &mut out), -1);
    assert!(has && out == 77, "an error leaves the outputs alone");
    text(minigraf_tx_last_error(tx))
}

fn next(cursor: *mut MiniGrafCursor) -> bool {
    let rows = minigraf_cursor_next_batch(cursor, 1);
    minigraf_string_free(rows);
    !rows.is_null()
}

#[test]
fn a_cursor_keeps_its_version_past_the_end_until_the_database_closes() {
    let db = minigraf_open_in_memory();
    let empty = minigraf_query(db, NUMBERS.as_ptr());
    assert_eq!(version(empty), 0);
    assert!(!next(empty));
    assert_eq!(version(empty), 0);
    minigraf_cursor_free(empty);

    put(db, 1);
    put(db, 2);
    let pq = minigraf_prepare(db, NUMBERS.as_ptr());
    let filtered = c"(query [:find ?n :as-of 1 :where [?e :n ?n]])";
    let cursors = [
        (minigraf_query(db, NUMBERS.as_ptr()), 2),
        (minigraf_prepared_query(pq, std::ptr::null()), 2),
        (minigraf_query(db, filtered.as_ptr()), 1),
    ];
    put(db, 3);
    for (c, rows) in cursors {
        assert_eq!(version(c), 2);
        for _ in 0..rows {
            assert!(next(c));
            assert_eq!(version(c), 2);
        }
        assert!(!next(c));
        assert!(matches!(
            *unsafe { &*c }.cursor.lock().expect("lock"),
            Some(CursorState::Ended(Ok(2)))
        ));
        assert_eq!(version(c), 2);
        assert!(!next(c));
        assert!(minigraf_cursor_last_error(c).is_null());
    }
    let reading = minigraf_query(db, NUMBERS.as_ptr());
    assert!(next(reading));
    minigraf_prepared_free(pq);
    minigraf_close(db);
    for c in cursors.map(|(c, _)| c).into_iter().chain([reading]) {
        assert!(no_version(c).starts_with("[API-018]"));
        assert_eq!(
            minigraf_cursor_snapshot_version(c, std::ptr::null_mut()),
            -1
        );
        assert!(text(minigraf_cursor_last_error(c)).starts_with("[API-018]"));
        assert!(!next(c));
        assert!(minigraf_cursor_last_error(c).is_null());
        minigraf_cursor_free(c);
    }
}

#[test]
fn a_commit_gives_its_own_number() {
    let db = minigraf_open_in_memory();
    put(db, 1);
    let tx = minigraf_begin_write(db, std::ptr::null());
    stage(tx, c"(transact [[:a :n 2]])");
    stage(tx, c"(retract [[:e1 :n 1]])");
    let (mut has, mut out) = (true, 77);
    for (h, o) in [
        (std::ptr::null_mut(), &raw mut out),
        (&raw mut has, std::ptr::null_mut()),
        (std::ptr::null_mut(), std::ptr::null_mut()),
    ] {
        assert_eq!(minigraf_tx_commit_with_version(tx, h, o), -1);
        assert!(text(minigraf_tx_last_error(tx)).starts_with("[API-017]"));
    }
    assert!(has && out == 77);
    // Still open: a bad argument commits nothing.
    assert_eq!(commit(tx), Some(2));
    assert!(no_commit(tx).starts_with("[API-018]"));
    let nulls = minigraf_tx_commit_with_version(tx, std::ptr::null_mut(), std::ptr::null_mut());
    assert_eq!(nulls, -1);
    assert!(text(minigraf_tx_last_error(tx)).starts_with("[API-018]"));
    minigraf_tx_free(tx);

    let queried = minigraf_begin_write(db, std::ptr::null());
    stage(queried, NUMBERS);
    assert_eq!(commit(queried), None);
    minigraf_tx_free(queried);
    let absent = minigraf_begin_write(db, std::ptr::null());
    stage(absent, c"(retract [[:z :n 9]])");
    assert_eq!(commit(absent), Some(3));
    minigraf_tx_free(absent);

    let cursor = minigraf_query(db, NUMBERS.as_ptr());
    assert_eq!(version(cursor), 3);
    assert_eq!(
        minigraf_cursor_snapshot_version(cursor, std::ptr::null_mut()),
        -1
    );
    assert!(text(minigraf_cursor_last_error(cursor)).starts_with("[API-017]"));
    assert_eq!(version(cursor), 3);
    minigraf_cursor_free(cursor);

    let open = minigraf_begin_write(db, std::ptr::null());
    minigraf_close(db);
    assert!(no_commit(open).starts_with("[API-018]"));
    minigraf_tx_free(open);

    let mut out = 77;
    assert_eq!(
        minigraf_cursor_snapshot_version(std::ptr::null_mut(), &mut out),
        -1
    );
    assert_eq!(
        minigraf_tx_commit_with_version(std::ptr::null_mut(), &mut has, &mut out),
        -1
    );
    assert!(has && out == 77);
}

/// The cursor or transaction to call, set once the query exists.
#[derive(Default)]
struct Own {
    cursor: std::cell::Cell<*mut MiniGrafCursor>,
    tx: std::cell::Cell<*mut MiniGrafTx>,
    /// Calls made while a cursor or transaction was set.
    refused: std::cell::Cell<usize>,
}

unsafe extern "C" fn calls_back(
    _: *mut MiniGrafUdfContext,
    data: *mut c_void,
    _: *const c_char,
) -> c_int {
    let own = unsafe { &*data.cast::<Own>() };
    let busy = "the cursor is already reading a batch";
    if !own.cursor.get().is_null() {
        let c = own.cursor.get();
        assert_eq!(no_version(c), busy);
        let null_out = minigraf_cursor_snapshot_version(c, std::ptr::null_mut());
        assert_eq!(null_out, -1);
        assert_eq!(text(minigraf_cursor_last_error(c)), busy);
        assert!(minigraf_cursor_next_batch(c, 1).is_null());
        assert_eq!(text(minigraf_cursor_last_error(c)), busy);
        own.refused.set(own.refused.get() + 1);
    }
    if !own.tx.get().is_null() {
        assert!(no_commit(own.tx.get()).starts_with("[INT-001]"));
        let nulls = minigraf_tx_commit_with_version(
            own.tx.get(),
            std::ptr::null_mut(),
            std::ptr::null_mut(),
        );
        assert_eq!(nulls, -1);
        assert!(text(minigraf_tx_last_error(own.tx.get())).starts_with("[INT-001]"));
        own.refused.set(own.refused.get() + 1);
    }
    1
}

#[test]
fn a_user_function_cannot_call_what_runs_it() {
    let (send, done) = std::sync::mpsc::channel();
    std::thread::spawn(move || {
        let own = Own::default();
        let db = minigraf_open_in_memory();
        put(db, 1);
        let data = (&raw const own).cast_mut().cast();
        assert_eq!(
            minigraf_register_predicate(db, c"back?".as_ptr(), Some(calls_back), data, None),
            0
        );
        let q = c"(query [:find ?n :where [?e :n ?n] [(back? ?n)]])";
        let c = minigraf_query(db, q.as_ptr());
        own.cursor.set(c);
        assert!(next(c), "the batch goes on");
        assert!(
            minigraf_cursor_last_error(c).is_null(),
            "the batch succeeded"
        );
        own.cursor.set(std::ptr::null_mut());
        assert_eq!(version(c), 1);
        assert!(!next(c));
        minigraf_cursor_free(c);

        let tx = minigraf_begin_write(db, std::ptr::null());
        own.tx.set(tx);
        stage(tx, q);
        own.tx.set(std::ptr::null_mut());
        stage(tx, c"(transact [[:b :n 2]])");
        assert_eq!(commit(tx), Some(2));
        minigraf_tx_free(tx);
        assert_eq!(own.refused.get(), 2);
        minigraf_close(db);
        let _ = send.send(());
    });
    done.recv_timeout(std::time::Duration::from_secs(20))
        .expect("no deadlock or failure");
}

/// Core's page reads fail once the file is cut short.
#[cfg(unix)]
#[test]
fn a_failed_lookup_is_retried_while_reading_and_kept_after_the_end() {
    let dir = std::env::temp_dir().join(format!("minigraf-c-versions-{}", std::process::id()));
    let _ = std::fs::remove_dir_all(&dir);
    std::fs::create_dir_all(&dir).expect("dir");
    let path = dir.join("g.graph");
    {
        let db = minigraf::Minigraf::open(&path).expect("create");
        db.execute("(transact [[:e1 :n 1]])").expect("transact");
        db.checkpoint().expect("checkpoint");
    }
    let whole = std::fs::read(&path).expect("read");
    let c_path = CString::new(path.to_str().expect("utf8")).expect("cstring");
    let options = c"{\"read_only\": true, \"page_cache_size\": 0}";
    let db = minigraf_open_with_options(c_path.as_ptr(), options.as_ptr(), std::ptr::null_mut());
    assert!(!db.is_null(), "open");
    let reads = minigraf_query(db, NUMBERS.as_ptr());
    let ends = minigraf_query(db, NUMBERS.as_ptr());
    assert!(next(ends));
    let file = std::fs::OpenOptions::new()
        .write(true)
        .open(&path)
        .expect("open the file");
    file.set_len(0).expect("cut");

    let first = no_version(reads);
    assert!(!next(ends));
    assert!(
        minigraf_cursor_last_error(ends).is_null(),
        "the end is not an error"
    );
    std::io::Write::write_all(&mut &file, &whole).expect("restore");
    assert_eq!(version(reads), 1);
    for _ in 0..2 {
        assert_eq!(no_version(ends), first);
        assert!(!next(ends));
    }
    minigraf_cursor_free(reads);
    minigraf_close(db);
    assert!(no_version(ends).starts_with("[API-018]"));
    minigraf_cursor_free(ends);
    let _ = std::fs::remove_dir_all(&dir);
}
