"""python -m app.commands.sync_java_catalog_schema [--apply]. Defaults to a read-only preview."""
import argparse
import asyncio
import json

from app.db.session import AsyncSessionLocal, engine
from app.services.ingestion.schema.ontology import OntologyCache
from app.services.ontology.ontology_compiler import OntologyCompiler
from app.services.ontology.ontology_lifecycle import OntologyLifecycle


async def run(apply: bool):
    try:
        lifecycle = OntologyLifecycle(AsyncSessionLocal, OntologyCompiler(), OntologyCache(AsyncSessionLocal))
        return await lifecycle.sync_java_catalog(apply=apply)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    print(json.dumps(asyncio.run(run(args.apply)), ensure_ascii=True, indent=2))
