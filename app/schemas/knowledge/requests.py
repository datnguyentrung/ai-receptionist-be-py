"""Request schemas for knowledge governance APIs."""

from __future__ import annotations

from datetime import date

from pydantic import BaseModel, Field


class RichTextKnowledgeRequest(BaseModel):
    scope_key: str = Field(min_length=1)
    title: str = Field(min_length=1)
    content: str = Field(min_length=1)
    effective_from: date | None = None
    effective_to: date | None = None


class FaqKnowledgeRequest(BaseModel):
    scope_key: str = Field(min_length=1)
    question: str = Field(min_length=1)
    answer: str = Field(min_length=1)
    effective_from: date | None = None
    effective_to: date | None = None


class ReviewActionRequest(BaseModel):
    reason: str | None = None


class SchemaProposalCreateRequest(BaseModel):
    proposal_type: str = Field(min_length=1)
    technical_name: str = Field(min_length=1)
    scope_key: str = Field(min_length=1)
    entity_type: str | None = None
    reason: str = ""
