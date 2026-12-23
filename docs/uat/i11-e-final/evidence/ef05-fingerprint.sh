#!/usr/bin/env bash
# EF-05: отпечаток данных (count + md5 по каждой таблице public), вывод: table|rows|md5
# Требует заранее выставленные PG* env и имя БД аргументом.
set -Eeuo pipefail
DB="$1"
tables=$(psql -XAt -v ON_ERROR_STOP=1 -d "$DB" -c "select tablename from pg_tables where schemaname='public' order by 1")
printf '%s\n' "$tables" | while read -r t; do
  [[ -z "$t" ]] && continue
  psql -XAt -v ON_ERROR_STOP=1 -d "$DB" -c \
    "select '$t|' || count(*) || '|' || md5(coalesce(string_agg(x::text, E'\\n' order by x::text), '')) from public.\"$t\" x"
done
