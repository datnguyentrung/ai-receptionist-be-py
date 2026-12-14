"""Versioned upgrade of protected Java bindings, without modifying business or knowledge facts."""
from sqlalchemy import delete, select

from app.models import OntologyAlias, OntologyEntityType, OntologyProperty
from app.services.ontology.seeds.layer1_business import LAYER_1_CONTRACT_VERSION, LAYER_1_ENTITY_TYPES

RETIRED_ENTITIES = frozenset({"training_plan_requirement", "training_plan_access_rule"})
RETIRED_PROPERTIES = {"training_plan": {"name"}, "class_schedule": {"location"}}


async def catalog_sync_plan(session, version_id) -> dict:
    entities = list((await session.scalars(select(OntologyEntityType).where(
        OntologyEntityType.ontology_version_id == version_id))).all())
    expected = {s["technical_name"] for s in LAYER_1_ENTITY_TYPES}
    stale = []
    for entity in entities:
        if entity.technical_name in expected:
            meta = entity.metadata_ or {}
            binding = meta.get("sourceBinding") or meta.get("source_binding") or {}
            if binding.get("contractVersion") != LAYER_1_CONTRACT_VERSION:
                stale.append(entity.technical_name)
    return {"contractVersion": LAYER_1_CONTRACT_VERSION,
            "retiredEntities": sorted(e.technical_name for e in entities if e.technical_name in RETIRED_ENTITIES),
            "missingEntities": sorted(expected - {e.technical_name for e in entities}),
            "staleBindings": sorted(stale)}


async def reconcile_catalog_draft(session, target) -> dict:
    from app.services.ontology.seeds.runner import seed_ontology_in_session
    entities = list((await session.scalars(select(OntologyEntityType).where(
        OntologyEntityType.ontology_version_id == target.id))).all())
    for entity in entities:
        if entity.technical_name in RETIRED_ENTITIES:
            # PostgreSQL cascades only within this new draft; archived versions/facts remain intact.
            await session.execute(delete(OntologyEntityType).where(OntologyEntityType.id == entity.id))
        elif entity.technical_name in RETIRED_PROPERTIES:
            await session.execute(delete(OntologyProperty).where(
                OntologyProperty.entity_type_id == entity.id,
                OntologyProperty.technical_name.in_(RETIRED_PROPERTIES[entity.technical_name])))
        if entity.technical_name == "training_plan_addon":
            await session.execute(delete(OntologyAlias).where(
                OntologyAlias.ontology_version_id == target.id,
                OntologyAlias.entity_type_id == entity.id,
                OntologyAlias.alias.in_(["vo phuc", "dung cu", "phu phi"])))
    await session.flush()
    return await seed_ontology_in_session(session, target_version=target, reconcile_business=True)
