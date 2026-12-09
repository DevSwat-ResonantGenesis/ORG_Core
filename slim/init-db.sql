-- One Postgres serves both hostnames the services use (postgres and memory_postgres).
CREATE DATABASE resonant_memory OWNER resonant;
CREATE DATABASE resonant_ast OWNER resonant;
CREATE EXTENSION IF NOT EXISTS vector;
\connect resonant_memory
CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pg_trgm;
