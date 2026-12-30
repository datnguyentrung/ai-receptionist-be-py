"""Services package.

Ontology exports are resolved lazily (PEP 562) so lightweight subpackages such as
`app.services.inference` can be imported without eagerly loading GraphRAG/ontology modules.
"""

from importlib import import_module
from typing import TYPE_CHECKING, Any

_LAZY_EXPORTS: dict[str, str] = {
    "OntologyAliasService": ".ontology.ontology_alias_service",
    "OntologyCompiledSnapshotService": ".ontology.ontology_compiled_snapshot_service",
    "OntologyCompiler": ".ontology.ontology_compiler",
    "OntologyEntityTypeService": ".ontology.ontology_entity_type_service",
    "OntologyLifecycle": ".ontology.ontology_lifecycle",
    "OntologyPropertyService": ".ontology.ontology_property_service",
    "OntologyRelationshipService": ".ontology.ontology_relationship_service",
    "OntologyVersionService": ".ontology.ontology_version_service",
    "SchemaContextService": ".ontology.schema_context",
}

if TYPE_CHECKING:
    from .ontology.ontology_alias_service import OntologyAliasService
    from .ontology.ontology_compiled_snapshot_service import OntologyCompiledSnapshotService
    from .ontology.ontology_compiler import OntologyCompiler
    from .ontology.ontology_entity_type_service import OntologyEntityTypeService
    from .ontology.ontology_lifecycle import OntologyLifecycle
    from .ontology.ontology_property_service import OntologyPropertyService
    from .ontology.ontology_relationship_service import OntologyRelationshipService
    from .ontology.ontology_version_service import OntologyVersionService
    from .ontology.schema_context import SchemaContextService

__all__ = list(_LAZY_EXPORTS.keys())


def __getattr__(name: str) -> Any:
    module_path = _LAZY_EXPORTS.get(name)
    if module_path is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module = import_module(module_path, __name__)
    value = getattr(module, name)
    globals()[name] = value
    return value

