#!/usr/bin/env bash
set -euo pipefail

if [[ ! -s "$PGDATA/PG_VERSION" ]]; then
    # Stage the backup on the same volume so a partial copy is never started.
    install -d -o postgres -g postgres -m 0700 "$(dirname "$PGDATA")"
    backup_dir="$(mktemp -d "$(dirname "$PGDATA")/replica-backup.XXXXXX")"
    trap 'rm -rf -- "$backup_dir"' EXIT
    chown postgres:postgres "$backup_dir"

    gosu postgres psql -h db -U hotel -d hotel -v ON_ERROR_STOP=1 \
        -f /etc/postgresql/p12-replication.sql
    gosu postgres pg_basebackup -h db -U hotel -D "$backup_dir" \
        -R -X stream -S replica --checkpoint=fast
    mv -T "$backup_dir" "$PGDATA"
fi

exec docker-entrypoint.sh postgres
