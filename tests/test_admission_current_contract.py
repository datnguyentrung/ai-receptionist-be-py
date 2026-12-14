import asyncio
from app.agent.tools import admission_tools


def test_admission_conditions_do_not_call_deleted_java_api(monkeypatch):
    async def forbidden(*args, **kwargs):
        raise AssertionError("Admission conditions must not call Java quota endpoints")
    async def knowledge(query, scope):
        assert scope == "admission_onboarding"
        return {"facts": [{"age": 6}], "passages": []}
    monkeypatch.setattr(admission_tools, "list_resource", forbidden)
    monkeypatch.setattr(admission_tools, "get_resource", forbidden)
    monkeypatch.setattr(admission_tools, "retrieve_scope_knowledge", knowledge)
    result = asyncio.run(admission_tools.search_admission_knowledge("Bé 6 tuổi học được không?"))
    assert result["resources"]["graphKnowledge"]["facts"] == [{"age": 6}]
    assert "trainingPlanRequirements" not in result["resources"]
