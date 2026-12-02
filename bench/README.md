# Nightly binding benchmarks (Refs project-minigraf/minigraf#776 P16)

Run from this worktree after building the local binding. No released package
is loaded as a fallback. Build on Linux:

```sh
CARGO_TARGET_DIR="$PWD/target/p16" cargo build --release --lib; cc -O2 -std=c11 -Wall -Wextra -Werror -Iinclude bench/nightly.c target/p16/release/libminigraf.a -lpthread -ldl -lm -o target/p16/nightly
target/p16/nightly --test
```

`--test` invokes each operation exactly once, checks fixed answers and reads
no timer. Omit it only in GitHub Actions to collect median latency (nanoseconds)
in `binding-results.json`. Do not run timed cases on a developer laptop or
on the occupied benchmark machine.

IDs use `binding/c/` and the six suffixes
`prepared_execute/1k`, `cursor_batch_1/1k`, `cursor_batch_256/1k`,
`set_roundtrip/2`, `predicate/1k`, `aggregate/1k`.

Fixtures contain 1,000 deterministic integer facts and one two-element set.
Timing excludes setup, query preparation, function registration, and result
checks. It includes decoding C results and closing cursors. Each call builds its
own set input. The callbacks are written in C.

The [core binding benchmark guide](https://github.com/project-minigraf/minigraf/blob/main/docs/BINDING_BENCHMARKS.md)
lists runner assignments, how builds verify the core commit, Bencher testbeds,
and checks that still run by hand. The provisional allowance is 5–15 minutes per job, plus setup.
The core `bindings` matrix uses a temporary Cargo patch to build against the
core commit it measures without changing this repository's dependency.
In the original rollout, this binding PR had to merge before the core workflow
PRs. Phase B called for dispatching the core jobs one at a time, then checking
the uploaded results and benchmark history.
