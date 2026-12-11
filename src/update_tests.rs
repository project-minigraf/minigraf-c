use super::*;

const UPDATE: &str = "(update [:where [?e :task/status :draft] :retract [[?e $attr :draft]] :assert [[?e $attr $status]] :max-work $work :max-writes $writes])";
const QUERY: &str = "(query [:find ?s :where [?e :task/status ?s] :order-by [?s]])";

fn c(s: &str) -> CString {
    CString::new(s).expect("cstring")
}
fn take(s: *mut c_char) -> String {
    assert!(!s.is_null(), "expected result");
    let result = unsafe { CStr::from_ptr(s) }
        .to_str()
        .expect("utf8")
        .to_owned();
    minigraf_string_free(s);
    result
}
fn code(tx: *mut MiniGrafTx, result: *mut c_char, expected: &str) {
    assert!(result.is_null(), "expected error");
    let error = unsafe { CStr::from_ptr(minigraf_tx_last_error(tx)) }
        .to_str()
        .expect("error");
    assert!(error.starts_with(&format!("[{expected}]")), "{error}");
}
fn run(tx: *mut MiniGrafTx, q: &str, bindings: Option<&str>) -> *mut c_char {
    let bindings = bindings.map(c);
    minigraf_tx_execute_with(
        tx,
        c(q).as_ptr(),
        bindings.as_ref().map_or(std::ptr::null(), |b| b.as_ptr()),
    )
}
fn binds(work: i64, writes: i64) -> String {
    format!(
        r#"{{"attr":{{"type":"keyword","value":":task/status"}},"status":{{"type":"keyword","value":":ready"}},"work":{work},"writes":{writes}}}"#
    )
}

#[test]
fn update_bindings_errors_atomic_retry_and_lifecycle() {
    let db = minigraf_open_in_memory();
    let tx = minigraf_begin_write(db, std::ptr::null());
    take(minigraf_tx_execute(tx, c("(transact [[:a :task/status :draft] [:b :task/status :draft] [:c :task/status :draft]])").as_ptr()));
    let before = take(run(tx, QUERY, None));
    for (work, writes, expected) in [(0, 6, "QRY-016"), (1000, 1, "QRY-017"), (-1, 6, "PRS-115")] {
        code(tx, run(tx, UPDATE, Some(&binds(work, writes))), expected);
        assert_eq!(take(run(tx, QUERY, None)), before);
        assert!(minigraf_tx_last_error(tx).is_null());
    }
    code(tx, run(tx, UPDATE, None), "API-022");
    code(
        tx,
        run(
            tx,
            UPDATE,
            Some(&binds(1000, 6).replace("\"keyword\"", "\"string\"")),
        ),
        "API-024",
    );
    code(tx, minigraf_tx_execute(tx, c(UPDATE).as_ptr()), "API-010");
    for q in [
        "(transact [[:x :v 1]])",
        "(retract [[:a :task/status :draft]])",
        "(rule [(r ?e) [?e :task/status :draft]])",
    ] {
        code(tx, run(tx, q, None), "API-029");
    }
    for (q, expected) in [
        (
            "(update [:where [?e :task/status ?s] :assert [[?e :x 1]] :retract [[?e :x 1]] :max-work 1000 :max-writes 0])",
            "QRY-018",
        ),
        (
            "(update [:where [?e :task/status ?s] :assert [[?e ?e 1]] :max-work 1000 :max-writes 10])",
            "QRY-020",
        ),
    ] {
        code(tx, run(tx, q, None), expected);
        assert_eq!(take(run(tx, QUERY, None)), before);
    }
    assert_eq!(
        take(run(tx, UPDATE, Some(&binds(1000, 6)))),
        "{\"ok\":true}"
    );
    let result: serde_json::Value = serde_json::from_str(&take(run(
        tx,
        "(query [:find ?s :where [?e :task/status $status] [?e :task/status ?s] [(keyword? ?s)]])",
        Some(&binds(1000, 6)),
    )))
    .expect("json");
    assert_eq!(
        result["results"],
        serde_json::json!([[":ready"], [":ready"], [":ready"]])
    );
    assert_eq!(minigraf_tx_commit(tx), 0);
    code(tx, run(tx, "invalid", Some("invalid")), "API-018");
    code(tx, minigraf_tx_execute(tx, std::ptr::null()), "API-018");
    minigraf_tx_free(tx);
    let tx = minigraf_begin_write(db, std::ptr::null());
    minigraf_close(db);
    code(tx, run(tx, "invalid", Some("invalid")), "API-018");
    minigraf_tx_free(tx);
}

#[test]
fn update_argument_decoding_and_nulls() {
    assert!(
        minigraf_tx_execute_with(std::ptr::null_mut(), std::ptr::null(), std::ptr::null())
            .is_null()
    );
    let db = minigraf_open_in_memory();
    let tx = minigraf_begin_write(db, std::ptr::null());
    let invalid = [0xffu8, 0];
    for (q, b) in [
        (std::ptr::null(), std::ptr::null()),
        (invalid.as_ptr().cast(), std::ptr::null()),
        (c"invalid".as_ptr(), invalid.as_ptr().cast()),
        (c"invalid".as_ptr(), c"{".as_ptr()),
    ] {
        code(tx, minigraf_tx_execute_with(tx, q, b), "API-017");
    }
    let literal =
        "(update [:where [?e :absent ?v] :assert [[?e :x ?v]] :max-work 100 :max-writes 0])";
    assert_eq!(take(run(tx, literal, None)), "{\"ok\":true}");
    assert!(minigraf_tx_last_error(tx).is_null());
    assert_eq!(minigraf_tx_rollback(tx), 0);
    code(
        tx,
        minigraf_tx_execute_with(tx, invalid.as_ptr().cast(), invalid.as_ptr().cast()),
        "API-018",
    );
    minigraf_tx_free(tx);
    minigraf_close(db);
}

unsafe extern "C" fn reenter(
    _: *mut MiniGrafUdfContext,
    data: *mut c_void,
    _: *const c_char,
) -> c_int {
    let tx = data.cast::<MiniGrafTx>();
    code(tx, run(tx, "invalid", Some("invalid")), "INT-001");
    code(tx, minigraf_tx_execute(tx, std::ptr::null()), "INT-001");
    assert_eq!(minigraf_tx_commit(tx), -1);
    assert_eq!(minigraf_tx_rollback(tx), -1);
    1
}

#[test]
fn update_query_reentry_and_udf_rejection() {
    let db = minigraf_open_in_memory();
    let tx = minigraf_begin_write(db, std::ptr::null());
    assert_eq!(
        minigraf_register_predicate(db, c"reenter?".as_ptr(), Some(reenter), tx.cast(), None),
        0
    );
    take(minigraf_tx_execute(
        tx,
        c"(transact [[:a :task/status :draft]])".as_ptr(),
    ));
    let q = "(query [:find ?s :where [?e :task/status ?s] [(reenter? ?s)]])";
    let literal = take(minigraf_tx_execute(tx, c(q).as_ptr()));
    assert_eq!(take(run(tx, q, None)), literal);
    let result: serde_json::Value = serde_json::from_str(&literal).expect("json");
    assert_eq!(result["results"], serde_json::json!([[":draft"]]));
    code(
        tx,
        run(
            tx,
            "(update [:where [?e :task/status ?s] [(reenter? ?s)] :assert [[?e :x 1]] :max-work 100 :max-writes 10])",
            None,
        ),
        "QRY-019",
    );
    take(run(tx, UPDATE, Some(&binds(1000, 2))));
    assert_eq!(minigraf_tx_commit(tx), 0);
    minigraf_tx_free(tx);
    minigraf_close(db);
}

#[test]
fn empty_update_does_not_take_a_transaction_count() {
    let db = minigraf_open_in_memory();
    let mut before = 0;
    assert_eq!(minigraf_current_tx_count(db, &mut before), 0);
    let tx = minigraf_begin_write(db, std::ptr::null());
    let q = "(update [:where [?e :absent ?v] :assert [[?e :copy ?v]] :max-work 0 :max-writes 0])";
    assert_eq!(
        take(minigraf_tx_execute(tx, c(q).as_ptr())),
        "{\"ok\":true}"
    );
    assert_eq!(take(run(tx, q, None)), "{\"ok\":true}");
    assert_eq!(minigraf_tx_commit(tx), 0);
    let mut after = 0;
    assert_eq!(minigraf_current_tx_count(db, &mut after), 0);
    assert_eq!(after, before);
    minigraf_tx_free(tx);
    minigraf_close(db);
}
