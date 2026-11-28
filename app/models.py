"""Authoritative relational model (blueprint Section 4).

Table names carry the logical schema as a prefix (``registry_``, ``contracts_`` ...) so the
same model runs on SQLite for the MVP and maps 1:1 onto PostgreSQL schemas later.
All primary keys are UUID strings; human-readable numbers are unique only within scope.
"""
import uuid
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import (JSON, Boolean, DateTime, ForeignKey, ForeignKeyConstraint, Integer, Numeric,
                        String, Text, UniqueConstraint)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base


def uid() -> str:
    return str(uuid.uuid4())


def now() -> datetime:
    return datetime.now(timezone.utc)


# ---------------------------------------------------------------- identity
class User(Base):
    __tablename__ = "identity_users"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    username: Mapped[str] = mapped_column(String(80), unique=True)
    full_name: Mapped[str] = mapped_column(String(200))
    roles: Mapped[list] = mapped_column(JSON, default=list)          # global roles
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    clearance: Mapped[str] = mapped_column(String(20), default="CONFIDENTIAL")
    email: Mapped[str | None] = mapped_column(String(254), unique=True, nullable=True)  # used to match invitations
    password_hash: Mapped[str | None] = mapped_column(String(200), nullable=True)
    must_change_password: Mapped[bool] = mapped_column(Boolean, default=True)
    password_changed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    failed_logins: Mapped[int] = mapped_column(Integer, default=0)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Authenticator app (TOTP, ADR-0007). Secrets are encrypted; pending = scanned but not yet confirmed.
    totp_secret_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    totp_pending_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    totp_enabled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    totp_last_step: Mapped[int | None] = mapped_column(Integer, nullable=True)      # replay protection


class IdentityProvider(Base):
    """An external sign-in provider (OpenID Connect), registered by an administrator."""
    __tablename__ = "identity_providers"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    name: Mapped[str] = mapped_column(String(100), unique=True)
    provider_type: Mapped[str] = mapped_column(String(40))            # app.idp.catalogue key
    issuer: Mapped[str] = mapped_column(String(500))
    client_id: Mapped[str] = mapped_column(String(300))
    client_secret_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    client_secret_env: Mapped[str | None] = mapped_column(String(100), nullable=True)
    scopes: Mapped[str] = mapped_column(String(300), default="openid email profile")
    button_label: Mapped[str] = mapped_column(String(100))
    allowed_domains: Mapped[list] = mapped_column(JSON, default=list)
    auto_provision: Mapped[bool] = mapped_column(Boolean, default=False)   # default: invite-only
    trust_unverified_email: Mapped[bool] = mapped_column(Boolean, default=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    # Directory group -> role mapping
    sync_roles: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    groups_claim: Mapped[str] = mapped_column(String(200), default="groups", server_default="groups")
    grant_ttl_days: Mapped[int] = mapped_column(Integer, default=30, server_default="30")   # 0 = never expire
    created_by: Mapped[str] = mapped_column(String(36))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class GroupRoleMapping(Base):
    """'Members of directory group X get roles Y' - globally, or on one project only."""
    __tablename__ = "identity_group_role_mappings"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    provider_id: Mapped[str] = mapped_column(ForeignKey("identity_providers.id", ondelete="CASCADE"))
    group_value: Mapped[str] = mapped_column(String(300))       # as the provider sends it: name, path or object ID
    label: Mapped[str] = mapped_column(String(200), default="")  # human description, e.g. the Entra group name
    project_id: Mapped[str | None] = mapped_column(ForeignKey("projects_projects.id", ondelete="CASCADE"), nullable=True)
    roles: Mapped[list] = mapped_column(JSON, default=list)
    created_by: Mapped[str] = mapped_column(String(36))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class DirectoryRoleGrant(Base):
    """A role a user holds because of a directory group. Kept apart from manually granted roles, refreshed at
    every company sign-in, withdrawn when the group, mapping or provider goes, and expires if not refreshed."""
    __tablename__ = "identity_directory_grants"
    __table_args__ = (UniqueConstraint("user_id", "mapping_id", "role", name="uq_directory_grant"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    user_id: Mapped[str] = mapped_column(ForeignKey("identity_users.id", ondelete="CASCADE"))
    provider_id: Mapped[str] = mapped_column(ForeignKey("identity_providers.id", ondelete="CASCADE"))
    mapping_id: Mapped[str] = mapped_column(ForeignKey("identity_group_role_mappings.id", ondelete="CASCADE"))
    project_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    role: Mapped[str] = mapped_column(String(60))
    granted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    refreshed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class ExternalIdentity(Base):
    """Links a provider's permanent subject ID to one OS account (never matched on email alone after linking)."""
    __tablename__ = "identity_external_identities"
    __table_args__ = (UniqueConstraint("provider_id", "subject", name="uq_provider_subject"),
                      UniqueConstraint("provider_id", "user_id", name="uq_provider_user"))
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    provider_id: Mapped[str] = mapped_column(ForeignKey("identity_providers.id", ondelete="CASCADE"))
    subject: Mapped[str] = mapped_column(String(255))
    user_id: Mapped[str] = mapped_column(ForeignKey("identity_users.id"))
    email_at_link: Mapped[str | None] = mapped_column(String(254), nullable=True)
    linked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class OIDCLoginState(Base):
    """One-time state for an in-flight sign-in (state, nonce, PKCE verifier); expires in minutes."""
    __tablename__ = "identity_oidc_states"
    state: Mapped[str] = mapped_column(String(100), primary_key=True)
    provider_id: Mapped[str] = mapped_column(String(36))
    nonce: Mapped[str] = mapped_column(String(100))
    code_verifier: Mapped[str] = mapped_column(String(128))
    browser_binding: Mapped[str] = mapped_column(String(64))           # sha256 of a cookie set at start
    link_user_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class UserSession(Base):
    """Server-side session. Only a SHA-256 of the token is stored; revocable; expires."""
    __tablename__ = "identity_sessions"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("identity_users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    client: Mapped[str] = mapped_column(String(300), default="")
    method: Mapped[str] = mapped_column(String(20), default="password", server_default="password")  # password | password+totp | sso


class MfaRecoveryCode(Base):
    """Single-use recovery code for a lost authenticator. Only the SHA-256 is stored."""
    __tablename__ = "identity_mfa_recovery_codes"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    user_id: Mapped[str] = mapped_column(ForeignKey("identity_users.id", ondelete="CASCADE"), index=True)
    code_hash: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class MfaChallenge(Base):
    """Password accepted, authenticator code still due. Short-lived, single-use, limited attempts."""
    __tablename__ = "identity_mfa_challenges"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("identity_users.id", ondelete="CASCADE"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    issue_bearer_token: Mapped[bool] = mapped_column(Boolean, default=False)


class ProjectMembership(Base):
    __tablename__ = "identity_project_memberships"
    __table_args__ = (UniqueConstraint("user_id", "project_id"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    user_id: Mapped[str] = mapped_column(ForeignKey("identity_users.id"))
    project_id: Mapped[str] = mapped_column(ForeignKey("projects_projects.id"))
    roles: Mapped[list] = mapped_column(JSON, default=list)          # project-scoped roles


# ---------------------------------------------------------------- registry
class Subcontractor(Base):
    __tablename__ = "registry_subcontractors"
    __table_args__ = (UniqueConstraint("country_code", "registration_number", name="uq_legal_identity"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    legal_name: Mapped[str] = mapped_column(String(300))
    registration_number: Mapped[str] = mapped_column(String(100))
    country_code: Mapped[str] = mapped_column(String(2))
    entity_status: Mapped[str] = mapped_column(String(30), default="ACTIVE")
    disciplines: Mapped[list] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Qualification(Base):
    __tablename__ = "registry_qualifications"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    subcontractor_id: Mapped[str] = mapped_column(ForeignKey("registry_subcontractors.id"))
    qualification_type: Mapped[str] = mapped_column(String(100))
    status: Mapped[str] = mapped_column(String(30), default="PENDING")
    valid_to: Mapped[str | None] = mapped_column(String(10), nullable=True)


# ---------------------------------------------------------------- projects
class Project(Base):
    __tablename__ = "projects_projects"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_code: Mapped[str] = mapped_column(String(40), unique=True)
    name: Mapped[str] = mapped_column(String(300))
    sector_code: Mapped[str] = mapped_column(String(40), default="PROCESS")
    location: Mapped[str] = mapped_column(String(200), default="")
    timezone: Mapped[str] = mapped_column(String(60), default="Asia/Kolkata")
    status: Mapped[str] = mapped_column(String(30), default="ACTIVE")


class MainContract(Base):
    __tablename__ = "projects_main_contracts"
    # (id, project_id) is unique so subcontracts can reference it with a composite FK.
    __table_args__ = (UniqueConstraint("id", "project_id", name="uq_main_contract_project"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects_projects.id"))
    contract_reference: Mapped[str] = mapped_column(String(100))
    employer_name: Mapped[str] = mapped_column(String(300))
    effective_date: Mapped[str | None] = mapped_column(String(10), nullable=True)
    status: Mapped[str] = mapped_column(String(30), default="EXECUTED")


class ProjectSubcontractor(Base):
    """Project-specific eligibility. Not a substitute for the subcontract record."""
    __tablename__ = "projects_project_subcontractors"
    __table_args__ = (UniqueConstraint("project_id", "subcontractor_id"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects_projects.id"))
    subcontractor_id: Mapped[str] = mapped_column(ForeignKey("registry_subcontractors.id"))
    eligibility_status: Mapped[str] = mapped_column(String(30), default="ELIGIBLE")
    package: Mapped[str] = mapped_column(String(200), default="")
    approved_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


# ---------------------------------------------------------------- contracts
class Subcontract(Base):
    __tablename__ = "contracts_subcontracts"
    __table_args__ = (
        # CRITICAL invariant (CON-01): the main contract must belong to the same project.
        ForeignKeyConstraint(["main_contract_id", "project_id"],
                             ["projects_main_contracts.id", "projects_main_contracts.project_id"],
                             name="fk_subcontract_main_contract_same_project"),
        UniqueConstraint("project_id", "subcontract_number"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects_projects.id"))
    main_contract_id: Mapped[str] = mapped_column(String(36), nullable=False)   # CON-02: never null
    subcontractor_id: Mapped[str] = mapped_column(ForeignKey("registry_subcontractors.id"))
    subcontract_number: Mapped[str] = mapped_column(String(60))
    scope_summary: Mapped[str] = mapped_column(Text)
    discipline: Mapped[str] = mapped_column(String(60), default="PIPING")
    currency: Mapped[str] = mapped_column(String(3), default="INR")
    contract_value: Mapped[Decimal] = mapped_column(Numeric(18, 2))
    status: Mapped[str] = mapped_column(String(40), default="DRAFT")
    created_by: Mapped[str] = mapped_column(String(36))
    executed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    baseline: Mapped[dict | None] = mapped_column(JSON, nullable=True)  # frozen execution baseline
    release_exception: Mapped[dict | None] = mapped_column(JSON, nullable=True)


class Amendment(Base):
    __tablename__ = "contracts_amendments"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    subcontract_id: Mapped[str] = mapped_column(ForeignKey("contracts_subcontracts.id"))
    amendment_number: Mapped[int] = mapped_column(Integer)
    field: Mapped[str] = mapped_column(String(60))
    old_value: Mapped[str] = mapped_column(Text)
    new_value: Mapped[str] = mapped_column(Text)
    reason: Mapped[str] = mapped_column(Text)
    requested_by: Mapped[str] = mapped_column(String(36))
    approved_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    status: Mapped[str] = mapped_column(String(30), default="PENDING")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class ContractClause(Base):
    __tablename__ = "contracts_clauses"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    document_revision_id: Mapped[str] = mapped_column(ForeignKey("documents_revisions.id"))
    main_contract_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    clause_reference: Mapped[str] = mapped_column(String(40))
    heading: Mapped[str] = mapped_column(String(300))
    text: Mapped[str] = mapped_column(Text)
    clause_type: Mapped[str] = mapped_column(String(40))
    source_passage_id: Mapped[str] = mapped_column(ForeignKey("documents_passages.id"))


class FlowdownMapping(Base):
    __tablename__ = "contracts_flowdown_mappings"
    __table_args__ = (UniqueConstraint("subcontract_id", "source_clause_id"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    subcontract_id: Mapped[str] = mapped_column(ForeignKey("contracts_subcontracts.id"))
    main_contract_id: Mapped[str] = mapped_column(String(36))
    source_clause_id: Mapped[str] = mapped_column(ForeignKey("contracts_clauses.id"))
    proposed_disposition: Mapped[str] = mapped_column(String(40))     # machine proposal
    proposed_rationale: Mapped[str] = mapped_column(Text)
    proposal_method: Mapped[str] = mapped_column(String(200), default="rules-v1")
    disposition: Mapped[str | None] = mapped_column(String(40), nullable=True)  # human decision
    rationale: Mapped[str | None] = mapped_column(Text, nullable=True)
    subcontract_treatment: Mapped[str | None] = mapped_column(Text, nullable=True)
    risk_level: Mapped[str] = mapped_column(String(10))
    review_status: Mapped[str] = mapped_column(String(20), default="PROPOSED")  # PROPOSED/APPROVED
    reviewed_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


# ---------------------------------------------------------------- documents
class Document(Base):
    __tablename__ = "documents_documents"
    __table_args__ = (UniqueConstraint("project_id", "document_number"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects_projects.id"))
    main_contract_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    subcontract_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    document_type: Mapped[str] = mapped_column(String(40))
    document_number: Mapped[str] = mapped_column(String(100))
    title: Mapped[str] = mapped_column(String(300))
    source_party: Mapped[str] = mapped_column(String(60), default="EMPLOYER")
    security_classification: Mapped[str] = mapped_column(String(20), default="CONFIDENTIAL")
    governing_revision_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    revisions: Mapped[list["DocumentRevision"]] = relationship(back_populates="document",
                                                                order_by="DocumentRevision.received_at")


class DocumentRevision(Base):
    __tablename__ = "documents_revisions"
    __table_args__ = (UniqueConstraint("document_id", "content_hash"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    document_id: Mapped[str] = mapped_column(ForeignKey("documents_documents.id"))
    revision_label: Mapped[str] = mapped_column(String(20))
    content_hash: Mapped[str] = mapped_column(String(64), index=True)
    object_key: Mapped[str] = mapped_column(String(200))
    filename: Mapped[str] = mapped_column(String(300))
    size_bytes: Mapped[int] = mapped_column(Integer)
    issued_at: Mapped[str | None] = mapped_column(String(10), nullable=True)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    effective_from: Mapped[str | None] = mapped_column(String(10), nullable=True)
    uploaded_by: Mapped[str] = mapped_column(String(36))
    source_channel: Mapped[str] = mapped_column(String(30), default="MANUAL_UPLOAD")
    # Ingestion state is separate from business status and contractual applicability.
    ingestion_state: Mapped[str] = mapped_column(String(30), default="RECEIVED")
    business_status: Mapped[str] = mapped_column(String(30), default="SUBMITTED")
    supersedes_revision_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    conflict_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    document: Mapped[Document] = relationship(back_populates="revisions")


class ProcessingJob(Base):
    __tablename__ = "documents_processing_jobs"
    __table_args__ = (UniqueConstraint("revision_id", "pipeline_version"),)   # idempotent (DOC-06/07)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    revision_id: Mapped[str] = mapped_column(ForeignKey("documents_revisions.id"))
    pipeline_version: Mapped[str] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(String(30), default="PENDING")
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(200), nullable=True)
    stats: Mapped[dict | None] = mapped_column(JSON, nullable=True)


class Passage(Base):
    __tablename__ = "documents_passages"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    revision_id: Mapped[str] = mapped_column(ForeignKey("documents_revisions.id"), index=True)
    job_id: Mapped[str] = mapped_column(ForeignKey("documents_processing_jobs.id"))
    seq: Mapped[int] = mapped_column(Integer)
    page_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    section_reference: Mapped[str | None] = mapped_column(String(60), nullable=True)
    cell_address: Mapped[str | None] = mapped_column(String(60), nullable=True)
    content_type: Mapped[str] = mapped_column(String(20), default="TEXT")
    text: Mapped[str] = mapped_column(Text)
    flags: Mapped[list] = mapped_column(JSON, default=list)   # e.g. EMBEDDED_INSTRUCTION


class ExtractionAssertion(Base):
    __tablename__ = "documents_extraction_assertions"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    passage_id: Mapped[str] = mapped_column(ForeignKey("documents_passages.id"))
    job_id: Mapped[str] = mapped_column(ForeignKey("documents_processing_jobs.id"))
    field_name: Mapped[str] = mapped_column(String(60))
    raw_value: Mapped[str] = mapped_column(Text)
    normalised_value: Mapped[str] = mapped_column(String(200))
    method: Mapped[str] = mapped_column(String(60))
    confidence: Mapped[float] = mapped_column(Numeric(4, 3))
    validation_status: Mapped[str] = mapped_column(String(20), default="PROPOSED")
    reviewer_id: Mapped[str | None] = mapped_column(String(36), nullable=True)


# ---------------------------------------------------------------- obligations
class Obligation(Base):
    __tablename__ = "obligations_obligations"
    __table_args__ = (UniqueConstraint("subcontract_id", "source_mapping_id"),)  # no duplicates on retry
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    obligation_number: Mapped[str] = mapped_column(String(30))
    subcontract_id: Mapped[str] = mapped_column(ForeignKey("contracts_subcontracts.id"))
    source_mapping_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    internal_control_origin: Mapped[str | None] = mapped_column(Text, nullable=True)
    origin_kind: Mapped[str] = mapped_column(String(30), default="CONTRACTUAL")  # or INTERNAL_CONTROL
    obligation_type: Mapped[str] = mapped_column(String(40))
    statement: Mapped[str] = mapped_column(Text)
    source_wording: Mapped[str] = mapped_column(Text)       # exact source text, kept apart from summary
    responsible_party: Mapped[str] = mapped_column(String(60), default="SUBCONTRACTOR")
    owner_role: Mapped[str] = mapped_column(String(60), default="contracts_manager")
    trigger: Mapped[str] = mapped_column(String(200), default="")
    notice_period_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    day_basis: Mapped[str] = mapped_column(String(20), default="CALENDAR")
    timezone: Mapped[str] = mapped_column(String(60), default="Asia/Kolkata")
    due_at: Mapped[str | None] = mapped_column(String(10), nullable=True)
    evidence_required: Mapped[str] = mapped_column(Text, default="")
    risk_level: Mapped[str] = mapped_column(String(10), default="MEDIUM")
    status: Mapped[str] = mapped_column(String(30), default="OPEN")


class EvidenceLink(Base):
    __tablename__ = "documents_evidence_links"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    obligation_id: Mapped[str] = mapped_column(ForeignKey("obligations_obligations.id"))
    document_revision_id: Mapped[str] = mapped_column(ForeignKey("documents_revisions.id"))
    submitted_by: Mapped[str] = mapped_column(String(36))
    submitted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    note: Mapped[str] = mapped_column(Text, default="")
    review_status: Mapped[str] = mapped_column(String(20), default="SUBMITTED")  # ACCEPTED/REJECTED
    reviewed_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    review_comment: Mapped[str | None] = mapped_column(Text, nullable=True)


# ---------------------------------------------------------------- execution events and variations (ADR-0008)
class ProjectEvent(Base):
    """A dated field or commercial event (instruction, access delay, site condition...). Facts only:
    whether it gives rise to entitlement is decided on a Variation, never here."""
    __tablename__ = "execution_project_events"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects_projects.id"), index=True)
    subcontract_id: Mapped[str | None] = mapped_column(ForeignKey("contracts_subcontracts.id"), nullable=True)
    event_number: Mapped[str] = mapped_column(String(20))
    event_type: Mapped[str] = mapped_column(String(30))
    occurred_on: Mapped[str] = mapped_column(String(10))        # ISO date the event happened (or became known)
    location: Mapped[str] = mapped_column(String(200), default="")
    description: Mapped[str] = mapped_column(Text)
    source_revision_id: Mapped[str | None] = mapped_column(ForeignKey("documents_revisions.id"), nullable=True)
    enabler_id: Mapped[str | None] = mapped_column(ForeignKey("execution_enablers.id"), nullable=True)
    recorded_by: Mapped[str] = mapped_column(String(36))
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


# ---------------------------------------------------------------- mobilisation and site enablers (ADR-0009)
class Enabler(Base):
    """A project facility or condition that subcontract work depends on: work front, power, water, laydown,
    crane, access road... Managed as a planned and verified deliverable, never informally."""
    __tablename__ = "execution_enablers"
    __table_args__ = (UniqueConstraint("project_id", "enabler_number"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects_projects.id"), index=True)
    enabler_number: Mapped[str] = mapped_column(String(20))
    enabler_type: Mapped[str] = mapped_column(String(30))
    name: Mapped[str] = mapped_column(String(300))
    location: Mapped[str] = mapped_column(String(200), default="")
    capacity: Mapped[str] = mapped_column(String(200), default="")
    responsible_party: Mapped[str] = mapped_column(String(20), default="EPC")     # EPC | EMPLOYER | SUBCONTRACTOR | OTHER
    cost_allocation: Mapped[str] = mapped_column(String(20), default="EPC")
    owner_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    planned_date: Mapped[str] = mapped_column(String(10))
    forecast_date: Mapped[str | None] = mapped_column(String(10), nullable=True)
    actual_date: Mapped[str | None] = mapped_column(String(10), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="PLANNED")            # PLANNED | READY_CLAIMED | READY | WITHDRAWN
    readiness_revision_id: Mapped[str | None] = mapped_column(ForeignKey("documents_revisions.id"), nullable=True)
    claimed_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    verified_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    notes: Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[str] = mapped_column(String(36))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class EnablerDependency(Base):
    __tablename__ = "execution_enabler_dependencies"
    enabler_id: Mapped[str] = mapped_column(ForeignKey("execution_enablers.id", ondelete="CASCADE"), primary_key=True)
    depends_on_id: Mapped[str] = mapped_column(ForeignKey("execution_enablers.id", ondelete="CASCADE"), primary_key=True)


class EnablerLink(Base):
    """Which subcontract needs the enabler, and by when (the need-by date drives lateness)."""
    __tablename__ = "execution_enabler_links"
    __table_args__ = (UniqueConstraint("enabler_id", "subcontract_id"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    enabler_id: Mapped[str] = mapped_column(ForeignKey("execution_enablers.id", ondelete="CASCADE"), index=True)
    subcontract_id: Mapped[str] = mapped_column(ForeignKey("contracts_subcontracts.id"), index=True)
    need_by_date: Mapped[str] = mapped_column(String(10))
    purpose: Mapped[str] = mapped_column(String(300), default="")


class MobilisationItem(Base):
    __tablename__ = "execution_mobilisation_items"
    __table_args__ = (UniqueConstraint("subcontract_id", "item_code"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    subcontract_id: Mapped[str] = mapped_column(ForeignKey("contracts_subcontracts.id"), index=True)
    item_code: Mapped[str] = mapped_column(String(20))
    line_no: Mapped[int] = mapped_column(Integer)
    category: Mapped[str] = mapped_column(String(20))
    title: Mapped[str] = mapped_column(String(300))
    responsible_party: Mapped[str] = mapped_column(String(20))
    mandatory: Mapped[bool] = mapped_column(Boolean, default=True)
    due_date: Mapped[str | None] = mapped_column(String(10), nullable=True)
    evidence_required: Mapped[str] = mapped_column(Text, default="")
    verifier_roles: Mapped[list] = mapped_column(JSON, default=list)
    enabler_id: Mapped[str | None] = mapped_column(ForeignKey("execution_enablers.id"), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="OPEN")      # OPEN | SUBMITTED | VERIFIED | WAIVED
    evidence_revision_id: Mapped[str | None] = mapped_column(ForeignKey("documents_revisions.id"), nullable=True)
    submitted_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    verified_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    review_comment: Mapped[str] = mapped_column(Text, default="")
    exception: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    source: Mapped[str] = mapped_column(String(20), default="TEMPLATE")   # TEMPLATE | MANUAL


class Variation(Base):
    __tablename__ = "commercial_variations"
    __table_args__ = (UniqueConstraint("subcontract_id", "variation_number"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects_projects.id"), index=True)
    subcontract_id: Mapped[str] = mapped_column(ForeignKey("contracts_subcontracts.id"), index=True)
    variation_number: Mapped[str] = mapped_column(String(20))
    title: Mapped[str] = mapped_column(String(300))
    description: Mapped[str] = mapped_column(Text, default="")
    category: Mapped[str | None] = mapped_column(String(30), nullable=True)
    initiated_by: Mapped[str] = mapped_column(String(20), default="EPC")          # EPC | SUBCONTRACTOR | EMPLOYER
    origin_event_id: Mapped[str | None] = mapped_column(ForeignKey("execution_project_events.id"), nullable=True)
    instruction_reference: Mapped[str] = mapped_column(String(200), default="")
    status: Mapped[str] = mapped_column(String(30), default="IDENTIFIED")
    currency: Mapped[str] = mapped_column(String(3), default="INR")
    # Notice (VAR-01): the clock comes from the subcontract's flowed-down notice obligation
    notice_obligation_id: Mapped[str | None] = mapped_column(ForeignKey("obligations_obligations.id"), nullable=True)
    notice_period_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    notice_day_basis: Mapped[str] = mapped_column(String(20), default="CALENDAR")
    notice_clock_start: Mapped[str | None] = mapped_column(String(10), nullable=True)
    notice_due_on: Mapped[str | None] = mapped_column(String(10), nullable=True)
    notice_given_on: Mapped[str | None] = mapped_column(String(10), nullable=True)
    notice_revision_id: Mapped[str | None] = mapped_column(ForeignKey("documents_revisions.id"), nullable=True)
    notice_risk_decision: Mapped[dict | None] = mapped_column(JSON, nullable=True)  # who accepted a late/missing notice, why
    # Entitlement
    entitlement_status: Mapped[str] = mapped_column(String(20), default="NOT_ASSESSED")
    entitlement_basis: Mapped[str] = mapped_column(Text, default="")
    entitlement_clauses: Mapped[list] = mapped_column(JSON, default=list)
    # Value ladder: kept separate, never overwritten by one another
    claimed_amount: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    assessed_amount: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    recommended_amount: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    approved_amount: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    claimed_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    assessed_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    recommended_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    approved_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_by: Mapped[str] = mapped_column(String(36))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    assessed_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    recommended_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    decided_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    decision_reason: Mapped[str] = mapped_column(Text, default="")
    amendment_id: Mapped[str | None] = mapped_column(ForeignKey("contracts_amendments.id"), nullable=True)
    items: Mapped[list["VariationItem"]] = relationship(back_populates="variation", cascade="all, delete-orphan",
                                                       order_by="VariationItem.line_no")


class VariationItem(Base):
    """A priced line. amount = quantity x rate, computed by the server in fixed-point decimals."""
    __tablename__ = "commercial_variation_items"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    variation_id: Mapped[str] = mapped_column(ForeignKey("commercial_variations.id", ondelete="CASCADE"), index=True)
    line_no: Mapped[int] = mapped_column(Integer)
    description: Mapped[str] = mapped_column(String(500))
    cost_type: Mapped[str] = mapped_column(String(20), default="OTHER")
    pricing_basis: Mapped[str] = mapped_column(String(20), default="CONTRACT_RATE")
    quantity: Mapped[Decimal] = mapped_column(Numeric(18, 3))
    unit: Mapped[str] = mapped_column(String(20))
    rate: Mapped[Decimal] = mapped_column(Numeric(18, 2))
    amount: Mapped[Decimal] = mapped_column(Numeric(18, 2))
    rate_reference: Mapped[str] = mapped_column(String(200), default="")      # BOQ row, quotation, schedule of rates
    variation: Mapped["Variation"] = relationship(back_populates="items")


class VariationEvidence(Base):
    __tablename__ = "commercial_variation_evidence"
    __table_args__ = (UniqueConstraint("variation_id", "document_revision_id", "kind"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    variation_id: Mapped[str] = mapped_column(ForeignKey("commercial_variations.id", ondelete="CASCADE"), index=True)
    document_revision_id: Mapped[str] = mapped_column(ForeignKey("documents_revisions.id"))
    kind: Mapped[str] = mapped_column(String(20))      # INSTRUCTION, NOTICE, QUOTATION, PROGRAMME, ...
    note: Mapped[str] = mapped_column(Text, default="")
    linked_by: Mapped[str] = mapped_column(String(36))
    linked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


# ---------------------------------------------------------------- measurement and payment advice (ADR-0010)
class PaymentTerms(Base):
    """Per-subcontract payment rules. Percentages are configuration, never hard-coded; each payment advice
    keeps a snapshot of the terms it was calculated with."""
    __tablename__ = "commercial_payment_terms"
    subcontract_id: Mapped[str] = mapped_column(ForeignKey("contracts_subcontracts.id"), primary_key=True)
    retention_percent: Mapped[Decimal] = mapped_column(Numeric(7, 4), default=Decimal("0"))
    retention_cap_percent: Mapped[Decimal | None] = mapped_column(Numeric(7, 4), nullable=True)  # of current value
    advance_amount: Mapped[Decimal] = mapped_column(Numeric(18, 2), default=Decimal("0"))
    advance_recovery_percent: Mapped[Decimal] = mapped_column(Numeric(7, 4), default=Decimal("0"))
    gst_percent: Mapped[Decimal] = mapped_column(Numeric(7, 4), default=Decimal("0"))
    tds_percent: Mapped[Decimal] = mapped_column(Numeric(7, 4), default=Decimal("0"))
    payment_due_days: Mapped[int] = mapped_column(Integer, default=30)
    retention_release_on_completion_percent: Mapped[Decimal] = mapped_column(Numeric(7, 4), default=Decimal("50"))
    defects_liability_months: Mapped[int] = mapped_column(Integer, default=12)
    source_reference: Mapped[str] = mapped_column(String(300), default="")      # e.g. "SC-101-01 cl. 14, Schedule 3"
    version: Mapped[int] = mapped_column(Integer, default=1)
    set_by: Mapped[str] = mapped_column(String(36))
    set_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Measurement(Base):
    """A measurement sheet (MB / RA-bill measurement) for a period. Verified jointly before it can be paid."""
    __tablename__ = "commercial_measurements"
    __table_args__ = (UniqueConstraint("subcontract_id", "mb_number"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    subcontract_id: Mapped[str] = mapped_column(ForeignKey("contracts_subcontracts.id"), index=True)
    mb_number: Mapped[str] = mapped_column(String(20))
    period_from: Mapped[str] = mapped_column(String(10))
    period_to: Mapped[str] = mapped_column(String(10))
    status: Mapped[str] = mapped_column(String(20), default="SUBMITTED")    # SUBMITTED | VERIFIED | RETURNED
    evidence_revision_id: Mapped[str] = mapped_column(ForeignKey("documents_revisions.id"))
    prepared_by: Mapped[str] = mapped_column(String(36))
    prepared_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    verified_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    comment: Mapped[str] = mapped_column(Text, default="")
    lines: Mapped[list["MeasurementLine"]] = relationship(back_populates="measurement", cascade="all, delete-orphan",
                                                         order_by="MeasurementLine.line_no")


class MeasurementLine(Base):
    __tablename__ = "commercial_measurement_lines"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    measurement_id: Mapped[str] = mapped_column(ForeignKey("commercial_measurements.id", ondelete="CASCADE"), index=True)
    line_no: Mapped[int] = mapped_column(Integer)
    boq_ref: Mapped[str] = mapped_column(String(60))
    description: Mapped[str] = mapped_column(String(500))
    unit: Mapped[str] = mapped_column(String(20))
    quantity: Mapped[Decimal] = mapped_column(Numeric(18, 3))
    rate: Mapped[Decimal] = mapped_column(Numeric(18, 2))
    amount: Mapped[Decimal] = mapped_column(Numeric(18, 2))
    measurement: Mapped["Measurement"] = relationship(back_populates="lines")


class PaymentAdvice(Base):
    """Prepared by commercial, approved by an approver, sent to accounts; accounts pays outside the system and
    uploads the receipt. Amounts are computed by the server; `calculation` keeps every step and its inputs."""
    __tablename__ = "commercial_payment_advices"
    __table_args__ = (UniqueConstraint("subcontract_id", "advice_number"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects_projects.id"), index=True)
    subcontract_id: Mapped[str] = mapped_column(ForeignKey("contracts_subcontracts.id"), index=True)
    advice_number: Mapped[str] = mapped_column(String(20))
    period_from: Mapped[str | None] = mapped_column(String(10), nullable=True)
    period_to: Mapped[str | None] = mapped_column(String(10), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="DRAFT")
    currency: Mapped[str] = mapped_column(String(3), default="INR")
    work_value: Mapped[Decimal] = mapped_column(Numeric(18, 2))
    advance_amount: Mapped[Decimal] = mapped_column(Numeric(18, 2), default=Decimal("0"))
    gross_amount: Mapped[Decimal] = mapped_column(Numeric(18, 2))
    retention_amount: Mapped[Decimal] = mapped_column(Numeric(18, 2))
    advance_recovery: Mapped[Decimal] = mapped_column(Numeric(18, 2))
    other_deductions: Mapped[Decimal] = mapped_column(Numeric(18, 2))
    gst_amount: Mapped[Decimal] = mapped_column(Numeric(18, 2))
    tds_amount: Mapped[Decimal] = mapped_column(Numeric(18, 2))
    net_payable: Mapped[Decimal] = mapped_column(Numeric(18, 2))
    paid_amount: Mapped[Decimal] = mapped_column(Numeric(18, 2), default=Decimal("0"))
    terms_snapshot: Mapped[dict] = mapped_column(JSON)
    calculation: Mapped[dict] = mapped_column(JSON)
    prepared_by: Mapped[str] = mapped_column(String(36))
    prepared_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    approved_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    due_date: Mapped[str | None] = mapped_column(String(10), nullable=True)
    decision_comment: Mapped[str] = mapped_column(Text, default="")
    lines: Mapped[list["PaymentAdviceLine"]] = relationship(back_populates="advice", cascade="all, delete-orphan",
                                                           order_by="PaymentAdviceLine.line_no")


class PaymentAdviceLine(Base):
    """What the advice pays for (MEASUREMENT line, incorporated VARIATION, ADVANCE) or deducts (DEDUCTION).
    `active` is cleared when the advice is cancelled, so the source can be advised again — never twice."""
    __tablename__ = "commercial_payment_advice_lines"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    advice_id: Mapped[str] = mapped_column(ForeignKey("commercial_payment_advices.id", ondelete="CASCADE"), index=True)
    line_no: Mapped[int] = mapped_column(Integer)
    source_type: Mapped[str] = mapped_column(String(20))
    source_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    description: Mapped[str] = mapped_column(String(500))
    amount: Mapped[Decimal] = mapped_column(Numeric(18, 2))
    evidence_revision_id: Mapped[str | None] = mapped_column(ForeignKey("documents_revisions.id"), nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    advice: Mapped["PaymentAdvice"] = relationship(back_populates="lines")


class PaymentRecord(Base):
    """Accounts' record of a payment made outside the system, with the uploaded receipt."""
    __tablename__ = "commercial_payment_records"
    __table_args__ = (UniqueConstraint("subcontract_id", "payment_reference"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    advice_id: Mapped[str] = mapped_column(ForeignKey("commercial_payment_advices.id"), index=True)
    subcontract_id: Mapped[str] = mapped_column(ForeignKey("contracts_subcontracts.id"))
    paid_on: Mapped[str] = mapped_column(String(10))
    amount: Mapped[Decimal] = mapped_column(Numeric(18, 2))
    mode: Mapped[str] = mapped_column(String(20))            # NEFT | RTGS | IMPS | CHEQUE | OTHER
    payment_reference: Mapped[str] = mapped_column(String(80))
    receipt_revision_id: Mapped[str] = mapped_column(ForeignKey("documents_revisions.id"))
    note: Mapped[str] = mapped_column(Text, default="")
    recorded_by: Mapped[str] = mapped_column(String(36))
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)

# ---------------------------------------------------------------- quality and HSE (ADR-0011)
class InspectionRequest(Base):
    """A request for QA inspection at an ITP point. The result needs the inspection report as evidence."""
    __tablename__ = "assurance_inspection_requests"
    __table_args__ = (UniqueConstraint("subcontract_id", "ir_number"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects_projects.id"), index=True)
    subcontract_id: Mapped[str] = mapped_column(ForeignKey("contracts_subcontracts.id"), index=True)
    ir_number: Mapped[str] = mapped_column(String(20))
    itp_reference: Mapped[str] = mapped_column(String(100))
    inspection_point: Mapped[str] = mapped_column(String(20))        # HOLD | WITNESS | REVIEW | SURVEILLANCE
    activity: Mapped[str] = mapped_column(String(300))
    location: Mapped[str] = mapped_column(String(200), default="")
    boq_ref: Mapped[str] = mapped_column(String(60), default="")
    requested_for: Mapped[str] = mapped_column(String(10))
    previous_ir_id: Mapped[str | None] = mapped_column(ForeignKey("assurance_inspection_requests.id"), nullable=True)
    attempt: Mapped[int] = mapped_column(Integer, default=1)
    status: Mapped[str] = mapped_column(String(30), default="REQUESTED")
    raised_by: Mapped[str] = mapped_column(String(36))
    raised_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    inspected_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    inspected_on: Mapped[str | None] = mapped_column(String(10), nullable=True)
    result_comment: Mapped[str] = mapped_column(Text, default="")
    report_revision_id: Mapped[str | None] = mapped_column(ForeignKey("documents_revisions.id"), nullable=True)


class NonConformance(Base):
    __tablename__ = "assurance_ncrs"
    __table_args__ = (UniqueConstraint("subcontract_id", "ncr_number"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects_projects.id"), index=True)
    subcontract_id: Mapped[str] = mapped_column(ForeignKey("contracts_subcontracts.id"), index=True)
    ncr_number: Mapped[str] = mapped_column(String(20))
    source_ir_id: Mapped[str | None] = mapped_column(ForeignKey("assurance_inspection_requests.id"), nullable=True)
    title: Mapped[str] = mapped_column(String(300))
    description: Mapped[str] = mapped_column(Text)
    location: Mapped[str] = mapped_column(String(200), default="")
    boq_ref: Mapped[str] = mapped_column(String(60), default="")
    requirement_reference: Mapped[str] = mapped_column(String(200), default="")   # spec / code clause not met
    severity: Mapped[str] = mapped_column(String(10))                # MINOR | MAJOR | CRITICAL
    hold_payment: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[str] = mapped_column(String(30), default="OPEN")
    evidence_revision_id: Mapped[str | None] = mapped_column(ForeignKey("documents_revisions.id"), nullable=True)
    raised_by: Mapped[str] = mapped_column(String(36))
    raised_on: Mapped[str] = mapped_column(String(10))
    root_cause: Mapped[str] = mapped_column(Text, default="")
    disposition: Mapped[str | None] = mapped_column(String(20), nullable=True)  # REWORK | REPAIR | USE_AS_IS | REJECT_REPLACE
    disposition_note: Mapped[str] = mapped_column(Text, default="")
    cost_responsibility: Mapped[str | None] = mapped_column(String(20), nullable=True)
    proposed_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    approved_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    closed_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    closed_on: Mapped[str | None] = mapped_column(String(10), nullable=True)
    closure_revision_id: Mapped[str | None] = mapped_column(ForeignKey("documents_revisions.id"), nullable=True)
    void_reason: Mapped[str] = mapped_column(Text, default="")


class HseEvent(Base):
    """Incident, near miss, unsafe act/condition or observation. Never deleted; reclassification keeps history."""
    __tablename__ = "assurance_hse_events"
    __table_args__ = (UniqueConstraint("project_id", "event_number"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects_projects.id"), index=True)
    subcontract_id: Mapped[str | None] = mapped_column(ForeignKey("contracts_subcontracts.id"), nullable=True, index=True)
    event_number: Mapped[str] = mapped_column(String(20))
    event_type: Mapped[str] = mapped_column(String(30))
    severity: Mapped[str] = mapped_column(String(30), default="NONE")
    occurred_on: Mapped[str] = mapped_column(String(10))
    occurred_time: Mapped[str] = mapped_column(String(5), default="")
    location: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text)
    immediate_action: Mapped[str] = mapped_column(Text, default="")
    persons_affected: Mapped[int] = mapped_column(Integer, default=0)   # a count only: no names or medical details
    lost_days: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(30), default="REPORTED")
    reported_by: Mapped[str] = mapped_column(String(36))
    reported_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    root_cause: Mapped[str] = mapped_column(Text, default="")
    findings: Mapped[str] = mapped_column(Text, default="")
    investigated_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    investigation_revision_id: Mapped[str | None] = mapped_column(ForeignKey("documents_revisions.id"), nullable=True)
    classification_history: Mapped[list] = mapped_column(JSON, default=list)
    closed_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    closed_on: Mapped[str | None] = mapped_column(String(10), nullable=True)


class CorrectiveAction(Base):
    __tablename__ = "assurance_corrective_actions"
    __table_args__ = (UniqueConstraint("project_id", "action_number"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects_projects.id"), index=True)
    subcontract_id: Mapped[str | None] = mapped_column(ForeignKey("contracts_subcontracts.id"), nullable=True)
    action_number: Mapped[str] = mapped_column(String(20))
    source_type: Mapped[str] = mapped_column(String(10))       # NCR | HSE
    source_id: Mapped[str] = mapped_column(String(36), index=True)
    description: Mapped[str] = mapped_column(Text)
    owner_party: Mapped[str] = mapped_column(String(20))       # SUBCONTRACTOR | EPC
    owner_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    due_date: Mapped[str] = mapped_column(String(10))
    status: Mapped[str] = mapped_column(String(20), default="OPEN")   # OPEN | DONE | VERIFIED
    evidence_revision_id: Mapped[str | None] = mapped_column(ForeignKey("documents_revisions.id"), nullable=True)
    done_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    done_on: Mapped[str | None] = mapped_column(String(10), nullable=True)
    verified_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    verified_on: Mapped[str | None] = mapped_column(String(10), nullable=True)
    comment: Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[str] = mapped_column(String(36))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class ManHours(Base):
    """Exposure hours per subcontract and month: the denominator for HSE rates."""
    __tablename__ = "assurance_manhours"
    __table_args__ = (UniqueConstraint("subcontract_id", "month"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    subcontract_id: Mapped[str] = mapped_column(ForeignKey("contracts_subcontracts.id"), index=True)
    month: Mapped[str] = mapped_column(String(7))               # YYYY-MM
    hours: Mapped[int] = mapped_column(Integer)
    source: Mapped[str] = mapped_column(String(200), default="")
    recorded_by: Mapped[str] = mapped_column(String(36))
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


# ---------------------------------------------------------------- closeout (ADR-0012)
class PunchItem(Base):
    """Outstanding work or defect found at walk-down. Category A blocks completion, B blocks the final
    certificate, C is minor but must still be cleared or carried with a recorded reason before closeout."""
    __tablename__ = "closeout_punch_items"
    __table_args__ = (UniqueConstraint("subcontract_id", "punch_number"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects_projects.id"), index=True)
    subcontract_id: Mapped[str] = mapped_column(ForeignKey("contracts_subcontracts.id"), index=True)
    punch_number: Mapped[str] = mapped_column(String(20))
    category: Mapped[str] = mapped_column(String(1))                 # A | B | C
    description: Mapped[str] = mapped_column(Text)
    location: Mapped[str] = mapped_column(String(200), default="")
    system_reference: Mapped[str] = mapped_column(String(100), default="")   # test pack / system / line
    raised_by: Mapped[str] = mapped_column(String(36))
    raised_on: Mapped[str] = mapped_column(String(10))
    target_date: Mapped[str | None] = mapped_column(String(10), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="OPEN")  # OPEN | CLEARED | VERIFIED | VOID
    cleared_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    cleared_on: Mapped[str | None] = mapped_column(String(10), nullable=True)
    evidence_revision_id: Mapped[str | None] = mapped_column(ForeignKey("documents_revisions.id"), nullable=True)
    verified_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    verified_on: Mapped[str | None] = mapped_column(String(10), nullable=True)
    comment: Mapped[str] = mapped_column(Text, default="")


class DossierItem(Base):
    """One required record in the handover dossier (as-builts, test packs, certificates, warranties, manuals)."""
    __tablename__ = "closeout_dossier_items"
    __table_args__ = (UniqueConstraint("subcontract_id", "item_code"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    subcontract_id: Mapped[str] = mapped_column(ForeignKey("contracts_subcontracts.id"), index=True)
    item_code: Mapped[str] = mapped_column(String(20))
    line_no: Mapped[int] = mapped_column(Integer)
    title: Mapped[str] = mapped_column(String(300))
    required_for: Mapped[str] = mapped_column(String(12))            # COMPLETION | FINAL
    mandatory: Mapped[bool] = mapped_column(Boolean, default=True)
    reviewer_roles: Mapped[list] = mapped_column(JSON, default=list)
    status: Mapped[str] = mapped_column(String(20), default="MISSING")  # MISSING | SUBMITTED | ACCEPTED | REJECTED | NOT_APPLICABLE
    evidence_revision_id: Mapped[str | None] = mapped_column(ForeignKey("documents_revisions.id"), nullable=True)
    submitted_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    reviewed_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    comment: Mapped[str] = mapped_column(Text, default="")


class CloseoutCertificate(Base):
    """COMPLETION (taking-over / mechanical completion) starts the defects liability period; FINAL (end of the
    defects period) confirms all defects made good. Each is issued by an approver other than its preparer, with
    the signed certificate as evidence and a snapshot of the gate checks at the moment of issue."""
    __tablename__ = "closeout_certificates"
    __table_args__ = (UniqueConstraint("subcontract_id", "kind"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects_projects.id"), index=True)
    subcontract_id: Mapped[str] = mapped_column(ForeignKey("contracts_subcontracts.id"), index=True)
    kind: Mapped[str] = mapped_column(String(12))                    # COMPLETION | FINAL
    certificate_number: Mapped[str] = mapped_column(String(30))
    effective_date: Mapped[str] = mapped_column(String(10))
    defects_period_ends: Mapped[str | None] = mapped_column(String(10), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="PROPOSED")   # PROPOSED | ISSUED | REJECTED
    evidence_revision_id: Mapped[str] = mapped_column(ForeignKey("documents_revisions.id"))
    remarks: Mapped[str] = mapped_column(Text, default="")
    gate_snapshot: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    proposed_by: Mapped[str] = mapped_column(String(36))
    proposed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    decided_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    decision_comment: Mapped[str] = mapped_column(Text, default="")


class FinalAccount(Base):
    """The agreed financial close of a subcontract. The statement is computed from approved records; it is
    frozen when the final account is agreed, with the subcontractor's signed acceptance as evidence."""
    __tablename__ = "closeout_final_accounts"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects_projects.id"), index=True)
    subcontract_id: Mapped[str] = mapped_column(ForeignKey("contracts_subcontracts.id"), unique=True)
    status: Mapped[str] = mapped_column(String(20), default="DRAFT")      # DRAFT | SUBMITTED | AGREED | CLOSED
    statement: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    acceptance_revision_id: Mapped[str | None] = mapped_column(ForeignKey("documents_revisions.id"), nullable=True)
    prepared_by: Mapped[str] = mapped_column(String(36))
    prepared_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    agreed_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    agreed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    closed_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    comment: Mapped[str] = mapped_column(Text, default="")

# ---------------------------------------------------------------- governance
# ---------------------------------------------------------------- performance scorecard (ADR-0013)
class PerformanceScorecard(Base):
    """A reproducible measurement of one subcontract's performance as of a date. The computed part (metrics,
    dimension scores, overall score, rating) is never edited; the reviewer's judgement is stored separately."""
    __tablename__ = "performance_scorecards"
    __table_args__ = (UniqueConstraint("subcontract_id", "period_end"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects_projects.id"), index=True)
    subcontract_id: Mapped[str] = mapped_column(ForeignKey("contracts_subcontracts.id"), index=True)
    subcontractor_id: Mapped[str] = mapped_column(ForeignKey("registry_subcontractors.id"), index=True)
    scorecard_number: Mapped[str] = mapped_column(String(40))
    period_end: Mapped[str] = mapped_column(String(10))
    model_version: Mapped[str] = mapped_column(String(20))
    model: Mapped[dict] = mapped_column(JSON)                         # weights, targets and minimum samples used
    context: Mapped[dict] = mapped_column(JSON)                       # discipline, value, man-hours, stage
    metrics: Mapped[list] = mapped_column(JSON)
    dimensions: Mapped[list] = mapped_column(JSON)
    overall_score: Mapped[Decimal | None] = mapped_column(Numeric(5, 1), nullable=True)
    coverage_percent: Mapped[Decimal] = mapped_column(Numeric(5, 1))
    rating: Mapped[str] = mapped_column(String(20))                   # A | B | C | D | INSUFFICIENT_DATA
    status: Mapped[str] = mapped_column(String(20), default="GENERATED")   # GENERATED | REVIEWED
    generated_by: Mapped[str] = mapped_column(String(36))
    generated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    recommendation: Mapped[str | None] = mapped_column(String(20), nullable=True)
    commentary: Mapped[str] = mapped_column(Text, default="")
    context_notes: Mapped[dict] = mapped_column(JSON, default=dict)  # dimension -> reviewer's context note
    reviewed_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AuditEvent(Base):
    """Append-only business-event ledger."""
    __tablename__ = "audit_events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    actor_id: Mapped[str] = mapped_column(String(36))
    action: Mapped[str] = mapped_column(String(80))
    object_type: Mapped[str] = mapped_column(String(60))
    object_id: Mapped[str] = mapped_column(String(36))
    project_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    before: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    after: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)


class IdempotencyRecord(Base):
    __tablename__ = "audit_idempotency_keys"
    key: Mapped[str] = mapped_column(String(120), primary_key=True)
    actor_id: Mapped[str] = mapped_column(String(36))
    request_hash: Mapped[str] = mapped_column(String(64))
    response: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


# ---------------------------------------------------------------- AI layer (LLM-agnostic)
class LLMProvider(Base):
    """An administrator-registered model endpoint. Any provider; the core never depends on one."""
    __tablename__ = "knowledge_llm_providers"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    name: Mapped[str] = mapped_column(String(100), unique=True)
    provider_type: Mapped[str] = mapped_column(String(40))          # key into app.llm.catalogue.CATALOGUE
    base_url: Mapped[str] = mapped_column(String(500))
    model: Mapped[str] = mapped_column(String(200))
    api_key_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    api_key_env: Mapped[str | None] = mapped_column(String(100), nullable=True)   # preferred in production
    key_hint: Mapped[str | None] = mapped_column(String(12), nullable=True)
    data_zone: Mapped[str] = mapped_column(String(10), default="CLOUD")            # PRIVATE | CLOUD
    temperature: Mapped[float] = mapped_column(Numeric(3, 2), default=0)
    max_tokens: Mapped[int] = mapped_column(Integer, default=800)
    timeout_s: Mapped[int] = mapped_column(Integer, default=60)
    extra: Mapped[dict] = mapped_column(JSON, default=dict)          # api_version, extra headers ...
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_by: Mapped[str] = mapped_column(String(36))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class AppSetting(Base):
    __tablename__ = "identity_app_settings"
    key: Mapped[str] = mapped_column(String(80), primary_key=True)
    value: Mapped[dict] = mapped_column(JSON)


class LLMCall(Base):
    """Metadata of every model call. Prompt and response content are never logged."""
    __tablename__ = "audit_llm_calls"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    provider_id: Mapped[str] = mapped_column(String(36))
    provider_name: Mapped[str] = mapped_column(String(100))
    model: Mapped[str] = mapped_column(String(200))
    purpose: Mapped[str] = mapped_column(String(40))
    ok: Mapped[bool] = mapped_column(Boolean)
    latency_ms: Mapped[int] = mapped_column(Integer)
    prompt_chars: Mapped[int] = mapped_column(Integer)
    response_chars: Mapped[int] = mapped_column(Integer, default=0)
    outcome: Mapped[str] = mapped_column(String(300), default="")
