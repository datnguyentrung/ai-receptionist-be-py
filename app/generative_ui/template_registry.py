"""Central A2UI Template Registry for deterministic business forms and local UI."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from app.agent.tools.lead_registration_tools import TbotLeadInput
from app.generative_ui.catalog import load_catalog
from app.generative_ui.models import ClientCapabilities
from app.generative_ui.validator import validate_a2ui_messages

if TYPE_CHECKING:
    from app.generative_ui.action_registry import ActionRegistry

_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class TemplateDisplayConfig(BaseModel):
    presentation: Literal["sheet", "modal", "inline"] = "sheet"
    title: str = Field(min_length=1, max_length=200)
    subtitle: str | None = Field(default=None, max_length=500)
    submit_label: str = Field(default="Xác nhận", alias="submitLabel", max_length=80)
    cancel_label: str | None = Field(default="Đóng", alias="cancelLabel", max_length=80)

    model_config = ConfigDict(populate_by_name=True)


class CompiledTemplateBundle(BaseModel):
    template_id: str = Field(alias="templateId")
    version: str
    template_hash: str = Field(alias="templateHash")
    domain: str
    submit_action: str = Field(alias="submitAction")
    auth_required_for_submit: bool = Field(alias="authRequiredForSubmit")
    display: TemplateDisplayConfig
    surface: dict[str, Any]

    model_config = ConfigDict(populate_by_name=True)


@dataclass(frozen=True, slots=True)
class TemplateFieldSpec:
    name: str
    component: str
    label: str
    required: bool = False
    placeholder: str | None = None


@dataclass(frozen=True, slots=True)
class UiTemplateDefinition:
    template_id: str
    version: str
    domain: str
    submit_action: str
    input_schema: type[BaseModel]
    auth_policy: Literal["public", "authenticated"]
    required_components: tuple[str, ...]
    display: TemplateDisplayConfig
    fields: tuple[TemplateFieldSpec, ...]

    def sanitize_prefill(self, prefill: dict[str, Any] | None) -> dict[str, str]:
        allowed_names = {field.name for field in self.fields} & set(
            self.input_schema.model_fields
        )
        form_data: dict[str, str] = {field.name: "" for field in self.fields}
        if not isinstance(prefill, dict):
            return form_data
        for key, value in prefill.items():
            if key not in allowed_names or not isinstance(value, str):
                continue
            cleaned = value.strip()
            if not cleaned:
                continue
            if key == "birthDate" and not _ISO_DATE_RE.match(cleaned):
                continue
            form_data[key] = cleaned
        return form_data

    def build_surface(
        self,
        *,
        surface_id: str | None = None,
        prefill: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        catalog = load_catalog()
        resolved_surface_id = surface_id or f"tpl_{self.template_id}_{uuid4().hex[:12]}"
        form_data = self.sanitize_prefill(prefill)
        components: list[dict[str, Any]] = [
            {
                "id": "root",
                "component": "form",
                "title": self.display.title,
                "submitLabel": self.display.submit_label,
                "children": [field.name for field in self.fields],
                "action": {
                    "event": {
                        "name": self.submit_action,
                        "context": {},
                    }
                },
            }
        ]
        for field in self.fields:
            comp: dict[str, Any] = {
                "id": field.name,
                "component": field.component,
                "label": field.label,
                "required": field.required,
                "value": {"@path": f"/form/{field.name}"},
            }
            if field.placeholder:
                comp["placeholder"] = field.placeholder
            components.append(comp)

        surface = {
            "version": "1.0",
            "createSurface": {
                "surfaceId": resolved_surface_id,
                "catalogId": catalog.catalog_id,
                "components": components,
                "dataModel": {"form": form_data},
            },
        }
        validate_a2ui_messages([surface])
        return surface


class TemplateRegistry:
    def __init__(self, templates: list[UiTemplateDefinition] | None = None) -> None:
        self._templates: dict[tuple[str, str], UiTemplateDefinition] = {}
        for tpl in templates or []:
            key = (tpl.template_id, tpl.version)
            if key in self._templates:
                raise ValueError(f"Duplicate template: {tpl.template_id}@{tpl.version}")
            self._templates[key] = tpl

    def get(
        self, template_id: str, version: str | None = None
    ) -> UiTemplateDefinition | None:
        if version:
            return self._templates.get((template_id, version))
        matches = [
            tpl for (tid, _), tpl in self._templates.items() if tid == template_id
        ]
        if not matches:
            return None
        matches.sort(key=lambda t: t.version, reverse=True)
        return matches[0]

    def require(
        self, template_id: str, version: str | None = None
    ) -> UiTemplateDefinition:
        tpl = self.get(template_id, version)
        if tpl is None:
            raise ValueError(
                f"Unknown A2UI template: {template_id}@{version or 'latest'}"
            )
        return tpl

    def list_all(self) -> tuple[UiTemplateDefinition, ...]:
        return tuple(self._templates.values())

    def resolve_bundle(
        self,
        template_id: str,
        *,
        version: str | None = None,
        prefill: dict[str, Any] | None = None,
        capabilities: ClientCapabilities | None = None,
    ) -> CompiledTemplateBundle | None:
        tpl = self.get(template_id, version)
        if tpl is None:
            return None
        if capabilities is not None and capabilities.supported_component_types:
            supported = set(capabilities.supported_component_types)
            if not set(tpl.required_components).issubset(supported):
                return None
        surface = tpl.build_surface(
            surface_id=f"tpl_{tpl.template_id}_{tpl.version}",
            prefill=prefill,
        )
        hash_payload = json.dumps(
            {
                "templateId": tpl.template_id,
                "version": tpl.version,
                "display": tpl.display.model_dump(by_alias=True),
                "surface": surface,
            },
            sort_keys=True,
            ensure_ascii=False,
        ).encode("utf-8")
        template_hash = hashlib.sha256(hash_payload).hexdigest()[:16]
        from app.generative_ui.action_registry import action_registry

        submit_def = action_registry.get(tpl.submit_action)
        auth_required = (
            submit_def.auth_policy == "authenticated" if submit_def else True
        )
        return CompiledTemplateBundle(
            templateId=tpl.template_id,
            version=tpl.version,
            templateHash=template_hash,
            domain=tpl.domain,
            submitAction=tpl.submit_action,
            authRequiredForSubmit=auth_required,
            display=tpl.display,
            surface=surface,
        )

    def validate_all(self, registry_actions: ActionRegistry) -> None:
        for tpl in self._templates.values():
            tpl.build_surface()
            required_dto_fields = set(
                tpl.input_schema.model_json_schema().get("required", [])
            )
            template_required_fields = {
                f.name for f in tpl.fields if f.required
            }
            if not required_dto_fields.issubset(template_required_fields):
                missing = sorted(required_dto_fields - template_required_fields)
                raise ValueError(
                    f"Template '{tpl.template_id}' missing required DTO fields: {missing}"
                )
        registry_actions.validate_links(self)


TRIAL_REGISTRATION_TEMPLATE = UiTemplateDefinition(
    template_id="admission.trial_registration_form",
    version="1.0",
    domain="ADMISSION",
    submit_action="admission.register_lead",
    input_schema=TbotLeadInput,
    auth_policy="public",
    required_components=(
        "form",
        "text_input",
        "phone_input",
        "date_picker",
        "email_input",
    ),
    display=TemplateDisplayConfig(
        presentation="sheet",
        title="Đăng ký tập thử",
        subtitle=(
            "Điền thông tin để trung tâm ghi nhận nhu cầu và liên hệ hỗ trợ lịch tập thử. "
            "Cần đăng nhập trước khi gửi."
        ),
        submitLabel="Xác nhận ghi danh",
        cancelLabel="Đóng",
    ),
    fields=(
        TemplateFieldSpec(
            name="fullName",
            component="text_input",
            label="Họ tên học viên",
            required=True,
            placeholder="Nhập họ tên học viên",
        ),
        TemplateFieldSpec(
            name="phoneNumber",
            component="phone_input",
            label="Số điện thoại liên hệ",
            required=True,
            placeholder="Ví dụ: 0912345678",
        ),
        TemplateFieldSpec(
            name="birthDate",
            component="date_picker",
            label="Ngày sinh học viên",
            required=True,
        ),
        TemplateFieldSpec(
            name="email",
            component="email_input",
            label="Email (không bắt buộc)",
            required=False,
            placeholder="name@example.com",
        ),
        TemplateFieldSpec(
            name="note",
            component="text_input",
            label="Ghi chú thêm (không bắt buộc)",
            required=False,
            placeholder="Độ tuổi, khung giờ mong muốn...",
        ),
    ),
)

template_registry = TemplateRegistry([TRIAL_REGISTRATION_TEMPLATE])


__all__ = [
    "CompiledTemplateBundle",
    "TRIAL_REGISTRATION_TEMPLATE",
    "TemplateDisplayConfig",
    "TemplateFieldSpec",
    "TemplateRegistry",
    "UiTemplateDefinition",
    "template_registry",
]
