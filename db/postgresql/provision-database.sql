-- Run as the provisioning DBA in each new database, including restore targets.
\ir bootstrap-principals.sql
REVOKE ALL ON DATABASE :"DBNAME" FROM PUBLIC;
GRANT CONNECT ON DATABASE :"DBNAME" TO medarchive_migrator, medarchive_runtime, medarchive_backup;
GRANT USAGE, CREATE ON SCHEMA public TO medarchive_owner;
