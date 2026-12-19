#!/bin/sh
set -eu

export DENTCOURSE_TEST_PG_BIN="$(dirname "$(find /usr/lib/postgresql -name initdb -type f -print -quit)")"
test_dir="$(mktemp -d /tmp/dentcourse-tests.XXXXXX)"
cleanup() {
  "$DENTCOURSE_TEST_PG_BIN/pg_ctl" -D "$test_dir/data" -m fast -w stop >/dev/null 2>&1 || true
  rm -rf -- "$test_dir"
}
trap cleanup EXIT
mkdir "$test_dir/socket"
export DATABASE_URL="postgresql://dentcourse@/postgres?host=$test_dir/socket"
export DENTCOURSE_TEST_POSTGRES_LOG="$test_dir/postgres.log"
"$DENTCOURSE_TEST_PG_BIN/initdb" -D "$test_dir/data" -U dentcourse -A trust --locale=C.UTF-8 --encoding=UTF8 >/dev/null
"$DENTCOURSE_TEST_PG_BIN/pg_ctl" -D "$test_dir/data" -l "$DENTCOURSE_TEST_POSTGRES_LOG" \
  -o "-c listen_addresses='' -k $test_dir/socket -c log_parameter_max_length=0 -c log_error_verbosity=terse" -w start
python -m unittest discover -s tests -v
