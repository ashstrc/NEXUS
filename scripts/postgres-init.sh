#!/bin/sh
# The official entrypoint runs this once against its temporary Unix-socket server.
set -eu
psql -X -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname postgres <<'SQL'
\getenv app_password NEXUS_POSTGRES_PASSWORD
CREATE ROLE nexus LOGIN PASSWORD :'app_password';
CREATE DATABASE nexus OWNER nexus;
REVOKE CONNECT ON DATABASE nexus FROM PUBLIC;
SQL
