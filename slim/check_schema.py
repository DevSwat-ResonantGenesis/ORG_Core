"""Report model columns missing from the live database (tables shared between services can clash).

Run inside a service container:
  python - <engine_module> <base_module> [model_module ...] < check_schema.py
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

    def missing(conn):
        insp = __import__("sqlalchemy").inspect(conn)
        tables = set(insp.get_table_names())
        out = []
        for t in base.metadata.sorted_tables:
            if t.name not in tables:
                out.append(f"{t.name}: table missing")
                continue
            have = {c["name"] for c in insp.get_columns(t.name)}
            gone = [c.name for c in t.columns if c.name not in have]
            if gone:
                out.append(f"{t.name}: missing columns {', '.join(gone)}")
        return out

    async with engine.connect() as conn:
        problems = await conn.run_sync(missing)
    print("schema ok" if not problems else "\n".join(problems))


asyncio.run(main())
