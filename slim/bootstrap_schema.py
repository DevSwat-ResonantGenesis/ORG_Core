"""Create any missing tables for a service from its SQLAlchemy models (idempotent).

Run inside a service container:
  python - <engine_module> <base_module> [model_module ...] < bootstrap_schema.py
Some services (chat, memory, notifications, agent engine) never create their own tables; a fresh
database needs this once, and re-running only adds tables that are still missing.
"""
import asyncio
import importlib
import sys


async def main() -> None:
    engine_module, base_module, *model_modules = sys.argv[1:]
    engine = importlib.import_module(engine_module).engine
    base = importlib.import_module(base_module).Base
    for name in model_modules:
        importlib.import_module(name)
    async with engine.begin() as conn:
        before = set(await conn.run_sync(lambda c: __import__("sqlalchemy").inspect(c).get_table_names()))
        await conn.run_sync(base.metadata.create_all)
        after = set(await conn.run_sync(lambda c: __import__("sqlalchemy").inspect(c).get_table_names()))
    created = sorted(after - before)
    print(f"{len(base.metadata.tables)} model tables; created {len(created)}: {', '.join(created) or '-'}")


asyncio.run(main())
