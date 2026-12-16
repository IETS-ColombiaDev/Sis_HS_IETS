"""Esquemas Pydantic (validacion y serializacion de la API)."""
from __future__ import annotations

from datetime import date, datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator


# --------------------------------------------------------------------------- #
#  Auth / Users
# --------------------------------------------------------------------------- #
class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    email: str
    name: str
    first_name: str = ""
    last_name: str = ""
    picture: str
    role: str
    role_label: str = ""
    # "Ver como" (solo superadministrador): `role`, `role_label`, `permissions`
    # y `rateable_criteria` describen el perfil efectivo; `real_role` es el de
    # la cuenta y `acting_as` indica si hay una simulacion activa.
    real_role: str = ""
    real_role_label: str = ""
    acting_as: bool = False
    permissions: list[str] = []
    rateable_criteria: list[str] = []
    is_active: bool
    created_at: datetime
    last_login: datetime | None = None
    # Acceso con contrasena (produccion sin Google).
    has_password: bool = False
    must_change_password: bool = False
    locked_until: datetime | None = None
    failed_logins: int = 0
    password_changed_at: datetime | None = None
    # Acciones registradas en los últimos 30 días (solo en el listado de administración).
    actions_30d: int = 0


ROLE_PATTERN = "^(superadmin|evaluador_tecnico|evaluador_clinico|tomador_decisiones|revisor_pares)$"


class UserRoleUpdate(BaseModel):
    role: str = Field(pattern=ROLE_PATTERN)


class RoleOption(BaseModel):
    code: str
    label: str
    permissions: list[str]
    description: str = ""


class PermissionOption(BaseModel):
    code: str
    label: str
    description: str


class UserActiveUpdate(BaseModel):
    is_active: bool
    reason: str = Field(default="", max_length=500)


class UserCreate(BaseModel):
    email: str = Field(min_length=5, max_length=255)
    name: str = Field(default="", max_length=255)
    role: str = Field(pattern=ROLE_PATTERN)
    # Vacia: el sistema genera una contrasena temporal y la devuelve una sola vez.
    password: str = Field(default="", max_length=128)


class UserUpdate(BaseModel):
    name: str | None = Field(default=None, max_length=255)
    role: str | None = Field(default=None, pattern=ROLE_PATTERN)
    is_active: bool | None = None
    # Motivo del cambio de perfil o de estado; queda en la historia de la cuenta.
    reason: str = Field(default="", max_length=500)


class UserCredentialOut(BaseModel):
    """Respuesta de alta o restablecimiento: la contrasena temporal viaja una vez."""

    user: UserOut
    temporary_password: str = ""
    message: str = ""


class GoogleLoginIn(BaseModel):
    credential: str  # id_token JWT de Google Identity Services


class DevLoginIn(BaseModel):
    email: str
    name: str = ""


class PasswordLoginIn(BaseModel):
    email: str = Field(min_length=3, max_length=255)
    password: str = Field(min_length=1, max_length=128)


class PasswordChangeIn(BaseModel):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=1, max_length=128)


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: UserOut


# --------------------------------------------------------------------------- #
#  Sources
# --------------------------------------------------------------------------- #
class SourceBase(BaseModel):
    title: str
    url: str = ""
    category: str = ""
    authors: str = ""
    year: str = ""
    description: str = ""
    relation_iets: str = ""
    language: str = ""
    resource_type: str = ""
    link_status: str = ""
    scrape_enabled: bool = True
    tags: str = ""
    connector: str = "html"
    connector_config: dict | None = None
    scan_interval_hours: int = 24
    catalog_code: str = ""
    entity_type: str = ""
    access_level: str = ""
    country: str = ""
    sync_frequency: str = ""
    rate_limit_rpm: int | None = None
    requires_api_key: bool = False
    terms_url: str = ""
    provides_fields: list | None = None
    aliases: list | None = None
    verification_status: str = ""
    catalog_note: str = ""
    is_contrast: bool = False
    catalog_active: bool = True
    # Matriz EH y flujo de escaneo por fuente.
    source_level: str = ""
    priority_level: str = ""
    tech_types: list | None = None
    matrix_ref: str = ""
    matrix_origin: str = ""
    entry_urls: list | None = None
    reference_urls: list | None = None
    material_type: str = ""
    access_path: str = ""
    consult_info: str = ""
    observations: str = ""
    usage_restrictions: str = ""
    scan_profile: dict | None = None


class SourceCreate(SourceBase):
    pass


class SourceQuickCreate(BaseModel):
    """Alta rapida: solo nombre y URL (el bloque es opcional)."""
    title: str
    url: str
    category: str = ""


class SourceUpdate(BaseModel):
    title: str | None = None
    url: str | None = None
    category: str | None = None
    authors: str | None = None
    year: str | None = None
    description: str | None = None
    relation_iets: str | None = None
    language: str | None = None
    resource_type: str | None = None
    link_status: str | None = None
    scrape_enabled: bool | None = None
    tags: str | None = None
    connector: str | None = None
    connector_config: dict | None = None
    scan_interval_hours: int | None = None
    catalog_code: str | None = None
    entity_type: str | None = None
    access_level: str | None = None
    country: str | None = None
    sync_frequency: str | None = None
    rate_limit_rpm: int | None = None
    requires_api_key: bool | None = None
    terms_url: str | None = None
    terms_accepted_at: datetime | None = None
    robots_checked_at: datetime | None = None
    robots_allowed: bool | None = None
    health_status: str | None = None
    provides_fields: list | None = None
    aliases: list | None = None
    verification_status: str | None = None
    catalog_note: str | None = None
    is_contrast: bool | None = None
    catalog_active: bool | None = None
    scrape_enabled: bool | None = None
    source_level: str | None = None
    priority_level: str | None = None
    tech_types: list | None = None
    matrix_ref: str | None = None
    matrix_origin: str | None = None
    entry_urls: list | None = None
    reference_urls: list | None = None
    material_type: str | None = None
    access_path: str | None = None
    consult_info: str | None = None
    observations: str | None = None
    usage_restrictions: str | None = None
    scan_profile: dict | None = None


class SourceOut(SourceBase):
    model_config = ConfigDict(from_attributes=True)

    id: int
    last_scraped_at: datetime | None = None
    created_at: datetime
    updated_at: datetime
    findings_count: int = 0
    last_error: str = ""
    failure_streak: int = 0
    circuit_open_until: datetime | None = None
    terms_accepted_at: datetime | None = None
    robots_checked_at: datetime | None = None
    robots_allowed: bool | None = None
    health_status: str = ""
    last_ok_at: datetime | None = None
    schema_signature: str = ""
    retired: bool = False
    last_probe_at: datetime | None = None
    last_probe_detail: dict | None = None
    next_review_due: datetime | None = None
    # Procedencia de la URL frente a la matriz EH (catalog_service.url_provenance).
    url_origin: str = ""
    url_origin_label: str = ""
    matrix_url: str = ""
    url_note: str = ""


# --------------------------------------------------------------------------- #
#  Findings
# --------------------------------------------------------------------------- #
class FindingBase(BaseModel):
    title: str
    url: str = ""
    summary: str = ""
    technology: str = ""
    technology_type: str = ""
    horizon: str = ""
    phase: str = ""
    therapeutic_area: str = ""
    published_date: str = ""
    status: str = "nuevo"
    screening_score: int = 0


class FindingCreate(FindingBase):
    source_id: int


class FindingUpdate(BaseModel):
    title: str | None = None
    url: str | None = None
    summary: str | None = None
    technology: str | None = None
    technology_type: str | None = None
    horizon: str | None = None
    phase: str | None = None
    therapeutic_area: str | None = None
    published_date: str | None = None
    status: str | None = None
    screening_score: int | None = Field(None, ge=0, le=100)
    # Por qué se cambia el estado (por ejemplo, el motivo del descarte). Queda en la historia.
    reason: str | None = Field(None, max_length=500)


class FindingBulkStatusIn(BaseModel):
    ids: list[int] = Field(min_length=1, max_length=200)
    status: str
    reason: str = Field(default="", max_length=500)


class FindingOut(FindingBase):
    model_config = ConfigDict(from_attributes=True)

    id: int
    source_id: int
    source_title: str = ""
    source_category: str = ""
    source_url: str = ""
    raw_content: str = ""
    link: str = ""  # url + resaltado de la cita: abre la pagina sobre el texto de la senal
    # RF-001: pagina consultada, tipo de enlace, verificacion y evidencia de captura.
    query_url: str = ""
    link_type: str = ""
    link_status: str = ""
    link_http: int | None = 0
    link_checked_at: datetime | None = None
    evidence: dict | None = None
    created_at: datetime
    updated_at: datetime
    recommendations_count: int = 0
    notes_count: int = 0
    technology_id: int | None = None


# --------------------------------------------------------------------------- #
#  Recommendations
# --------------------------------------------------------------------------- #
class RecommendationCreate(BaseModel):
    finding_id: int | None = None
    title: str = ""
    content: str = ""
    impact: str = ""


class RecommendationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    finding_id: int | None
    title: str
    content: str
    impact: str
    model_used: str
    created_by: str
    created_at: datetime
    status: str = "borrador"
    validated_by: str = ""
    validated_at: datetime | None = None
    updated_by: str = ""
    updated_at: datetime | None = None
    # Contexto para la pantalla: de donde sale el informe y como se hizo.
    origin: str = "manual"
    edited: bool = False
    words: int = 0
    finding_title: str = ""
    technology_id: int | None = None
    technology_name: str = ""


class RecommendationUpdate(BaseModel):
    title: str | None = None
    content: str | None = None
    impact: str | None = None


class RecommendationReopenIn(BaseModel):
    reason: str = Field(default="", max_length=300)


class RecommendationHistoryEvent(BaseModel):
    kind: str
    label: str
    detail: str = ""
    at: str = ""
    by: str = ""


class GenerateRecommendationIn(BaseModel):
    finding_id: int


# --------------------------------------------------------------------------- #
#  Notes (notas de trabajo del equipo)
# --------------------------------------------------------------------------- #
class NoteCreate(BaseModel):
    entity_type: str = "general"  # finding | source | recommendation | general
    entity_id: int | None = None
    title: str = ""
    content: str
    pinned: bool = False


class NoteUpdate(BaseModel):
    title: str | None = None
    content: str | None = None
    pinned: bool | None = None


class NoteOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    entity_type: str
    entity_id: int | None = None
    title: str
    content: str
    author_email: str
    author_name: str
    pinned: bool
    created_at: datetime
    updated_at: datetime
    entity_label: str = ""
    # El elemento vinculado ya no existe (se eliminó después de escribir la nota).
    entity_missing: bool = False
    # El texto cambió después de crearla.
    edited: bool = False


class NoteHistoryEvent(BaseModel):
    kind: str
    label: str
    detail: str = ""
    at: str = ""
    by: str = ""


class AiEnhanceOut(BaseModel):
    ok: bool
    message: str = ""
    model_used: str = ""


# --------------------------------------------------------------------------- #
#  Scan / Scrape
# --------------------------------------------------------------------------- #
class ScrapeLogOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    source_id: int | None
    source_title: str = ""
    status: str
    items_found: int
    items_new: int
    message: str
    triggered_by: str
    started_at: datetime
    finished_at: datetime | None = None


class ScanRequest(BaseModel):
    source_ids: list[int] | None = None  # None => todas las habilitadas


class LinkPreviewIn(BaseModel):
    url: str


class PreviewCandidate(BaseModel):
    title: str
    technology_type: str = ""
    horizon: str = ""


class LinkPreviewOut(BaseModel):
    ok: bool
    url: str
    content_type: str = ""
    title: str = ""
    description: str = ""
    main_text: str = ""
    candidates: list[PreviewCandidate] = []
    candidates_count: int = 0
    pages_visited: int = 0
    message: str = ""


class ScanResult(BaseModel):
    logs: list[ScrapeLogOut]
    total_new: int
    total_found: int


# --------------------------------------------------------------------------- #
#  Chat
# --------------------------------------------------------------------------- #
class ChatMessageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    role: str
    content: str
    sources_used: str = ""
    created_at: datetime
    # Registros con los que se armó la respuesta, con enlace a cada uno.
    refs: list[dict] | None = None
    feedback: str = ""
    # La respuesta ya está guardada en la memoria del asistente.
    remembered: bool = False
    # Si la redactó el modelo de IA; si no, por qué (motivo ya explicado) y con qué modelo se intentó.
    ai_used: bool | None = None
    ai_error: str = ""
    model: str = ""


class ChatSessionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    title: str
    user_email: str
    scope: str = ""
    node_key: str = ""
    cycle_id: int | None = None
    graph_id: int | None = None
    created_at: datetime
    updated_at: datetime
    message_count: int = 0
    # Comienzo del último mensaje, para reconocer la conversación en la lista.
    preview: str = ""


class ChatSessionUpdate(BaseModel):
    title: str


class ChatSessionDetail(ChatSessionOut):
    messages: list[ChatMessageOut] = []
    # Elementos fijados como contexto de la conversación.
    context: list[dict] = []


class ChatContextIn(BaseModel):
    context: list[dict] = Field(default_factory=list, max_length=40)


class ChatFeedbackIn(BaseModel):
    feedback: str = ""


class ChatRememberIn(BaseModel):
    title: str
    content: str | None = None


class AssistantMemoryIn(BaseModel):
    title: str
    content: str


class AssistantMemoryUpdate(BaseModel):
    title: str | None = None
    content: str | None = None
    status: str | None = None


class ChatSendIn(BaseModel):
    session_id: int | None = None
    message: str
    scope: str = ""
    node_key: str = ""
    cycle_id: int | None = None
    graph_id: int | None = None
    # Elementos elegidos como contexto. `None` conserva los que ya tenía la conversación.
    context: list[dict] | None = None


class ChatSendOut(BaseModel):
    session: ChatSessionOut
    answer: ChatMessageOut
    model_used: str
    # Preguntas para seguir la conversación, en el idioma de la interfaz.
    suggestions: list[str] = []


# --------------------------------------------------------------------------- #
#  Dashboard / realtime / system
# --------------------------------------------------------------------------- #
class CountItem(BaseModel):
    label: str
    value: int


class DashboardStats(BaseModel):
    total_sources: int
    total_findings: int
    total_recommendations: int
    total_scrapes: int
    findings_last_7d: int
    by_category: list[CountItem]
    by_horizon: list[CountItem]
    by_technology_type: list[CountItem]
    by_status: list[CountItem]
    by_language: list[CountItem]
    top_sources: list[CountItem]
    recent_findings: list[FindingOut]
    last_scan: ScrapeLogOut | None = None


class WorkbenchStats(BaseModel):
    """Bandeja diaria del tecnico de escaneo de horizonte."""
    pending_review: int  # status=nuevo
    in_triage: int  # revisado
    prioritized: int  # priorizado
    high_priority: int  # priority_score >= 70
    needs_characterization: int  # priorizado o revisado sin ficha completa
    pending_recommendations: int  # priorizado sin recomendacion IA
    findings_last_7d: int
    # Señales capturadas por día en los últimos 7 días (fecha de Colombia), del más antiguo a hoy.
    findings_by_day: list[dict] = []
    sources_enabled: int
    last_scan: ScrapeLogOut | None = None
    queue: list[FindingOut]  # cola de trabajo (nuevos + alta prioridad)
    # Contexto metodologico (fases 1 y 2)
    active_cycle_id: int | None = None
    active_cycle_code: str = ""
    active_cycle_status: str = ""
    active_cycle_status_label: str = ""
    staging_unassigned: int = 0
    cycle_pending_rating: int = 0
    cycle_pending_for_me: int = 0
    cycle_prioritized: int = 0
    cycle_watchlist: int = 0
    my_criteria: list[str] = []


class StateVersionOut(BaseModel):
    version: int
    updated_at: datetime | None = None


class SystemStatus(BaseModel):
    gemini_enabled: bool
    gemini_model: str
    google_login_enabled: bool
    google_client_id: str
    dev_login_enabled: bool
    allowed_domain: str
    version: str
    recaptcha_site_key: str = ""
    ai_enabled: bool = False
    ai_provider: str = ""
    # Nombre visible del proveedor elegido y etiqueta "proveedor · modelo".
    ai_provider_name: str = ""
    ai_label: str = ""
    ai_model: str = ""
    ai_ocr_enabled: bool = False
    ai_web_enabled: bool = False
    # Usos de la IA encendidos (Configuración › IA) y modo de traducción de títulos.
    ai_features: dict[str, bool] = {}
    translation_mode: str = "otras_escrituras"
    password_login_enabled: bool = True
    environment: str = "development"
    password_min_length: int = 10
    firebase_db_enabled: bool = False
    firebase_db_synced: bool = False
    firebase_db_name: str = ""


# --------------------------------------------------------------------------- #
#  Configuracion (panel de administracion)
# --------------------------------------------------------------------------- #
class ConfigOut(BaseModel):
    gemini_enabled: bool
    gemini_has_key: bool
    gemini_key_masked: str = ""
    gemini_model: str = ""          # modelo preferido fijado (vacio = auto)
    gemini_active_model: str = ""   # modelo efectivamente en uso
    available_models: list[str] = []
    google_login_enabled: bool
    dev_login_enabled: bool
    allowed_domain: str
    total_sources: int = 0
    total_findings: int = 0
    version: str
    openfda_has_key: bool = False
    ncbi_has_key: bool = False
    ncbi_email: str = ""
    ai_enabled: bool = False
    ai_provider: str = "auto"
    ai_active_provider: str = ""
    ai_model: str = ""
    ai_ocr_enabled: bool = False
    ai_web_enabled: bool = True
    minimax_has_key: bool = False
    minimax_key_masked: str = ""
    minimax_model: str = ""
    minimax_active_model: str = ""
    minimax_available_models: list[str] = []
    minimax_vision_model: str = ""
    scan_max_tokens: int = 4096
    scan_max_pages: int = 8
    scan_fetch_timeout: int = 25
    scan_child_timeout: int = 15
    scan_ai_timeout: int = 120
    scan_retries: int = 3
    scan_pause_ms: int = 350
    ai_usage_prompt_tokens: int = 0
    ai_usage_completion_tokens: int = 0
    ai_usage_total_tokens: int = 0
    ai_usage_calls: int = 0
    ai_usage_last_at: str = ""
    ai_usage_last_model: str = ""
    minimax_plan_summary: str = ""


class ConfigUpdate(BaseModel):
    gemini_api_key: str | None = None  # None = no cambiar; "" = borrar
    gemini_model: str | None = None
    openfda_api_key: str | None = None
    ncbi_api_key: str | None = None
    ncbi_email: str | None = None
    minimax_api_key: str | None = None
    minimax_model: str | None = None
    ai_provider: str | None = None
    ai_ocr_enabled: bool | None = None
    ai_web_enabled: bool | None = None
    scan_max_tokens: int | None = None
    scan_max_pages: int | None = None
    scan_fetch_timeout: int | None = None
    scan_child_timeout: int | None = None
    scan_ai_timeout: int | None = None
    scan_retries: int | None = None
    scan_pause_ms: int | None = None


class ScanTraceStepOut(BaseModel):
    action: str = ""
    url: str = ""
    status: str = ""
    ms: int = 0
    detail: str = ""


class ScanTraceOut(BaseModel):
    at: str = ""
    kind: str = "scan"
    source: str = ""
    url: str = ""
    ok: bool = False
    status: str = ""
    elapsed_ms: int = 0
    pages_visited: int = 0
    items_found: int = 0
    items_new: int = 0
    ai: bool = False
    ocr: bool = False
    web_search: bool = False
    priority: str = ""
    source_level: str = ""
    message: str = ""
    steps: list[ScanTraceStepOut] = []


class ScanPromptOut(BaseModel):
    system: str
    user: str
    max_tokens: int
    max_pages: int
    max_chars: int
    placeholders: list[str] = []
    defaults: dict = {}


class ScanPromptUpdate(BaseModel):
    system: str | None = None
    user: str | None = None
    max_tokens: int | None = None
    max_pages: int | None = None
    max_chars: int | None = None


class GeminiTestIn(BaseModel):
    gemini_api_key: str | None = None  # opcional: probar una key sin guardarla
    minimax_api_key: str | None = None
    provider: str | None = None


class GeminiTestOut(BaseModel):
    ok: bool
    message: str
    model: str = ""
    available_models: list[str] = []
    provider: str = ""


# =========================================================================== #
#  FASE 0 - Auditoria
# =========================================================================== #
class AuditLogOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    user_email: str
    user_role: str
    ip_address: str
    occurred_at: datetime
    entity_type: str
    entity_id: str
    action: str
    old_value: dict | None = None
    new_value: dict | None = None
    request_id: str
    request_path: str
    action_label: str = ""
    entity_label: str = ""


class AuditPage(BaseModel):
    items: list[AuditLogOut]
    total: int
    limit: int
    offset: int


# =========================================================================== #
#  FASE 1 - Catalogos, ciclos, tecnologias
# =========================================================================== #
class CatalogItemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    code: str
    name: str
    description: str = ""
    sort_order: int = 0
    is_active: bool = True
    keywords: list[str] | None = None


class CatalogItemCreate(BaseModel):
    code: str
    name: str
    description: str = ""
    keywords: list[str] = []
    sort_order: int = 0


class CatalogItemUpdate(BaseModel):
    name: str | None = None
    description: str | None = None
    keywords: list[str] | None = None
    sort_order: int | None = None
    is_active: bool | None = None


class MethodologyParamOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    key: str
    value: str
    value_type: str
    description: str = ""
    updated_at: datetime


class MethodologyParamUpdate(BaseModel):
    value: str


class CycleBase(BaseModel):
    code: str
    opened_on: date
    data_cutoff_on: date
    bulletin_due_on: date | None = None
    notes: str = ""


class CycleCreate(CycleBase):
    pass


class CycleUpdate(BaseModel):
    code: str | None = None
    opened_on: date | None = None
    data_cutoff_on: date | None = None
    bulletin_due_on: date | None = None
    notes: str | None = None


class CycleStatusUpdate(BaseModel):
    status: str
    justification: str = ""


class CycleHistoryEvent(BaseModel):
    kind: str
    label: str
    detail: str = ""
    at: str = ""
    by: str = ""


class CycleSummary(BaseModel):
    total: int = 0
    assigned: int = 0
    filtered: int = 0
    excluded: int = 0
    prioritized: int = 0
    watchlist: int = 0
    not_prioritized: int = 0
    in_evaluation: int = 0
    published: int = 0


class CycleOut(CycleBase):
    model_config = ConfigDict(from_attributes=True)

    id: int
    year: int
    status: str
    status_label: str = ""
    is_historic: bool = False
    closed_at: datetime | None = None
    closed_by_name: str = ""
    created_at: datetime
    allowed_transitions: list[str] = []
    summary: CycleSummary = CycleSummary()


class CycleCarryOverIn(BaseModel):
    target_cycle_id: int


class TechnologyOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    commercial_name: str = ""
    inn_name: str = ""
    manufacturer: str = ""
    indication: str = ""
    mechanism: str = ""
    summary: str = ""
    url: str = ""
    nct_ids: list[str] = []
    cluster_id: int | None = None
    cluster_name: str = ""
    tech_type_id: int | None = None
    tech_type_name: str = ""
    suggested_cluster_id: int | None = None
    suggested_cluster_name: str = ""
    suggested_cluster_reason: str = ""
    condition: str = ""
    horizon: str = ""
    atc_code: str = ""
    icd10_codes: list[str] = []
    development_phase: str = ""
    regulatory_status: str = ""
    invima_registry: str = ""
    phase3_completion_date: date | None = None
    fda_approval_date: date | None = None
    ema_approval_date: date | None = None
    # D-07: fechas de aprobacion halladas y descarte sugerido por una regla.
    approval_info: dict | None = None
    discard_suggestion: dict | None = None
    # Datos de producto (RF-003).
    dosage_form: str = ""
    strength: str = ""
    route: str = ""
    brand: str = ""
    device_model: str = ""
    # Corroboracion entre fuentes (RF-002): fuentes distintas que la reportan.
    corroboration_count: int | None = 1
    corroboration_bonus: int | None = 0
    corroborating: list[dict] | None = []
    source_channel: str = "proactiva"
    source_id: int | None = None
    source_title: str = ""
    has_raw: bool = False
    raw_origin: str = ""
    # URL mas especifica de la senal (propia, del hallazgo o del crudo).
    signal_url: str = ""
    # URL de la fuente en el catalogo (la «fuente original» de la senal).
    source_url: str = ""
    legacy: bool | None = False
    # Tipo de enlace de la senal (RF-001): exacto | consulta | sin_enlace, y evidencia de captura.
    link_type: str = ""
    link_status: str = ""
    query_url: str = ""
    evidence: dict | None = None
    reliability_verdict: str = ""
    reliability_score: int | None = None
    finding_id: int | None = None
    captured_at: datetime
    captured_by: str = ""
    status: str = "capturada_no_asignada"
    status_label: str = ""
    screening_score: int = 0
    created_at: datetime
    updated_at: datetime
    # Contexto de ciclo (cuando se consulta dentro de un ciclo)
    cycle_id: int | None = None
    cycle_status: str = ""
    cycle_status_label: str = ""
    priority_pct: float | None = None
    priority_points: int | None = None
    frozen: bool = False
    previous_priority_pct: float | None = None
    carried_from_cycle_id: int | None = None
    criteria_rated: int = 0
    criteria_total: int = 6


class TechnologyUpdate(BaseModel):
    commercial_name: str | None = None
    inn_name: str | None = None
    manufacturer: str | None = None
    indication: str | None = None
    mechanism: str | None = None
    summary: str | None = None
    nct_ids: list[str] | None = None
    cluster_id: int | None = None
    tech_type_id: int | None = None
    condition: str | None = Field(None, pattern="^(emergente|nueva|ninguna)?$")
    atc_code: str | None = None
    icd10_codes: list[str] | None = None
    development_phase: str | None = None
    regulatory_status: str | None = None
    invima_registry: str | None = None
    phase3_completion_date: date | None = None
    fda_approval_date: date | None = None
    ema_approval_date: date | None = None
    dosage_form: str | None = Field(None, max_length=200)
    strength: str | None = Field(None, max_length=200)
    route: str | None = Field(None, max_length=120)
    brand: str | None = Field(None, max_length=200)
    device_model: str | None = Field(None, max_length=200)


class AssignToCycleIn(BaseModel):
    technology_ids: list[int]
    cycle_id: int | None = None  # None => ciclo activo


class AssignToCycleOut(BaseModel):
    cycle_id: int
    cycle_code: str
    assigned: int
    skipped: int
    rejected: list[str] = []


class StagingDiscardIn(BaseModel):

    technology_ids: list[int] = Field(min_length=1)
    reason: str = Field(min_length=5, max_length=1000)

    @field_validator("reason")
    @classmethod
    def _reason_not_blank(cls, value: str) -> str:
        value = value.strip()
        if len(value) < 5:
            raise ValueError("El motivo del descarte es obligatorio (mínimo 5 caracteres).")
        return value


class StagingRestoreIn(BaseModel):
    technology_ids: list[int] = Field(min_length=1)


class StagingSampleIn(BaseModel):
    """TEMPORAL: piloto de muestreo de la bandeja."""

    n: int = Field(95, ge=10, le=300)
    seed: int = Field(2026, ge=0, le=2**31 - 1)
    min_por_estrato: int = Field(5, ge=0, le=300)
    doble_revision: int = Field(20, ge=0, le=300)
    fuentes_prioritarias: list[int] = Field(default_factory=list, max_length=200)


class StagingBatchOut(BaseModel):
    affected: int
    rejected: list[str] = []


class ExclusionIn(BaseModel):
    reason_code: str
    note: str = ""


class StagingStats(BaseModel):
    total: int
    unassigned: int
    by_channel: list[CountItem] = []
    by_source: list[CountItem] = []
    without_cluster: int = 0
    without_tech_type: int = 0
    # RF-002: senales sin asignar que otra fuente tambien reporta.
    corroborated: int = 0
    discarded: int = 0
    # Senales de fuentes del inventario anterior (bandeja Legacy).
    legacy: int = 0


# =========================================================================== #
#  FASE 2 - Motor de priorizacion %P
# =========================================================================== #
class PriorityCriterionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    code: str
    version: int
    prompt: str
    short_label: str = ""
    role_scope: str = ""
    auto_prefill: bool = False
    sort_order: int = 0
    source_reference: str = ""


class PriorityScoreOut(BaseModel):
    criterion: str
    value: int | None = None
    justification: str = ""
    rated_by_email: str = ""
    rated_at: datetime | None = None
    auto_suggested: int | None = None
    auto_reason: str = ""
    can_rate: bool = False


class PriorityStateOut(BaseModel):
    cycle_id: int
    technology_id: int
    technology_name: str = ""
    complete: bool = False
    missing: list[str] = []
    rated: int = 0
    total_criteria: int = 6
    points: int | None = None
    priority_pct: float | None = None
    classification: str | None = None
    frozen: bool = False
    threshold_points: int = 4
    watch_points: int = 3
    threshold_pct_label: int = 70
    criteria: list[PriorityCriterionOut] = []
    scores: list[PriorityScoreOut] = []
    # Frente A: estado de la instancia y motivo por el que no se puede calificar.
    entry_status: str = ""
    rate_blocked_reason: str = ""


class RateCriterionIn(BaseModel):
    criterion: str = Field(pattern="^P[1-6]$")
    value: int = Field(ge=0, le=1)
    justification: str = ""


class PriorityQueueItem(BaseModel):
    technology_id: int
    cycle_id: int
    name: str
    cluster_name: str = ""
    tech_type_name: str = ""
    condition: str = ""
    status: str
    priority_pct: float | None = None
    points: int | None = None
    rated: int = 0
    total_criteria: int = 6
    frozen: bool = False
    pending_for_me: bool = False
    screening_score: int = 0
    # Frente A: referencia visible del arrastre entre ciclos.
    previous_priority_pct: float | None = None
    carried_from_cycle_id: int | None = None
    # Valor por criterio (1, 0 o None si falta) para dibujar la fila de la matriz.
    scores: dict[str, int | None] = {}
    my_missing: list[str] = []
    last_rated_at: datetime | None = None


class PriorityHistoryEvent(BaseModel):
    kind: str
    label: str
    detail: str = ""
    at: str = ""
    by: str = ""


# =========================================================================== #
#  FASE 3 - Filtrado, deduplicacion e INVIMA
# =========================================================================== #
class TechnologyBrief(BaseModel):
    """Ficha minima para comparar dos registros lado a lado."""

    id: int
    commercial_name: str = ""
    inn_name: str = ""
    manufacturer: str = ""
    indication: str = ""
    atc_code: str = ""
    nct_ids: list[str] = []
    condition: str = ""
    cluster_name: str = ""
    tech_type_name: str = ""
    source_name: str = ""
    captured_at: datetime | None = None
    status: str = ""
    screening_score: int = 0


class MergeProposalOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    technology_a_id: int
    technology_b_id: int
    cycle_id: int | None = None
    score: float = 0
    decisive: bool = False
    matched_on: list[str] = []
    detail: dict = {}
    status: str = "propuesta"
    kept_technology_id: int | None = None
    resolution_note: str = ""
    resolved_by: str = ""
    resolved_at: datetime | None = None
    detected_at: datetime | None = None
    technology_a: TechnologyBrief | None = None
    technology_b: TechnologyBrief | None = None


class MergeScanOut(BaseModel):
    detected: int = 0
    created: int = 0
    refreshed: int = 0
    pending: int = 0
    threshold: int = 85


class MergeResolveIn(BaseModel):
    keep_technology_id: int
    note: str = ""


class MergeDiscardIn(BaseModel):
    note: str = ""


class NoveltyOptionOut(BaseModel):
    code: str
    label: str
    requires_justification: bool = False


class InvimaMatchOut(BaseModel):
    registro: str = ""
    expediente: str = ""
    producto: str = ""
    titular: str = ""
    principio_activo: str = ""
    estado_registro: str = ""
    fecha_vencimiento: date | None = None
    score: float = 0
    matched_field: str = ""
    valid_registry: bool = False


class InvimaIndexOut(BaseModel):
    total_records: int = 0
    synced_at: datetime | None = None
    age_days: int | None = None
    stale: bool = True
    stale_after_days: int = 30
    warning: str = ""
    last_status: str = ""
    last_source: str = ""
    last_message: str = ""


class InvimaSyncOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    source: str = ""
    status: str = ""
    rows_ingested: int = 0
    rows_updated: int = 0
    message: str = ""
    started_at: datetime | None = None
    finished_at: datetime | None = None
    triggered_by: str = ""


class NoveltyOut(BaseModel):
    cycle_id: int
    technology_id: int
    technology_name: str = ""
    option_code: str = ""
    option_label: str = ""
    justification: str = ""
    requires_justification: bool = False
    invima_checked_at: datetime | None = None
    invima_match_count: int = 0
    invima_best_score: float = 0
    invima_registry: str = ""
    invima_holder: str = ""
    invima_status: str = ""
    has_valid_registry: bool = False
    sala_especializada_concept: str = ""
    sala_especializada_ref: str = ""
    assessed_by: str = ""
    assessed_at: datetime | None = None
    can_qualify: bool = False
    blocking_reason: str = ""
    matches: list[InvimaMatchOut] = []
    index: InvimaIndexOut | None = None


class NoveltyIn(BaseModel):
    option_code: str
    justification: str = ""
    sala_especializada_concept: str = ""
    sala_especializada_ref: str = ""


class UniqueListItem(BaseModel):
    technology_id: int
    commercial_name: str = ""
    inn_name: str = ""
    manufacturer: str = ""
    tech_type_name: str = ""
    condition: str = ""
    atc_code: str = ""
    icd10_codes: list[str] = []
    nct_ids: list[str] = []
    status: str = ""
    priority_pct: float | None = None
    invima_registry: str = ""


class UniqueListCluster(BaseModel):
    cluster_code: str
    cluster_name: str
    count: int = 0
    items: list[UniqueListItem] = []


class UniqueListOut(BaseModel):
    cycle_id: int
    cycle_code: str = ""
    cycle_status: str = ""
    frozen: bool = False
    generated_at: datetime | None = None
    total: int = 0
    excluded_count: int = 0
    merged_count: int = 0
    clusters: list[UniqueListCluster] = []


class ScreeningStats(BaseModel):
    pending_merges: int = 0
    confirmed_merges: int = 0
    assigned: int = 0
    qualified: int = 0
    excluded: int = 0
    novelty_assessed: int = 0
    invima_checked: int = 0
    dedup_threshold: int = 85
    invima_index: InvimaIndexOut | None = None
    exclusion_reasons: dict[str, str] = {}


class NormalizationOut(BaseModel):
    technology_id: int
    corregido: dict = {}
    rechazado: dict = {}
    sugerencias: dict = {}


# --------------------------------------------------------------------------- #
#  Fase 4: ingesta y postulacion
# --------------------------------------------------------------------------- #
class ConnectorOut(BaseModel):
    code: str
    label: str
    description: str = ""
    min_interval: float = 0.0
    requires_url: bool = False


class MatrixCreateChoice(BaseModel):
    key: str
    title: str | None = None
    url: str | None = None
    connector: str | None = None
    detection: str | None = None
    access_level: str | None = None
    enable_ingest: bool | None = None
    follow_keywords: list[str] | None = None
    search_terms: list[str] | None = None
    entry_urls: list[str] | None = None
    frequency: str | None = None
    rationale: str | None = None
    origin: str | None = None


class MatrixApplyIn(BaseModel):
    token: str
    create: list[MatrixCreateChoice] = []
    update: list[str] = []
    overwrite: bool = False
    persist: bool = True


class IngestRunIn(BaseModel):
    source_ids: list[int] = []
    process_now: bool = False


class IngestJobOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    connector: str = ""
    source_id: int | None = None
    source_title: str = ""
    status: str
    attempts: int = 0
    items_found: int = 0
    items_new: int = 0
    message: str = ""
    triggered_by: str = ""
    origin: str = "manual"
    scheduled_for: datetime | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    created_at: datetime | None = None


class IngestRunOut(BaseModel):
    jobs: list[IngestJobOut]
    queued: int = 0
    processed: int = 0


class ManualReviewEntry(BaseModel):
    at: datetime | None = None
    by: str = ""
    outcome: str = ""
    outcome_label: str = ""
    note: str = ""
    signals: int = 0


class ManualReviewItem(BaseModel):
    id: int
    title: str
    url: str = ""
    catalog_code: str = ""
    matrix_ref: str = ""
    access_path: str = ""
    consult_info: str = ""
    usage_restrictions: str = ""
    catalog_note: str = ""
    frequency: str = ""
    interval_hours: int = 168
    next_review_due: datetime | None = None
    due: bool = True
    never_reviewed: bool = True
    overdue_days: int = 0
    last_review: ManualReviewEntry | None = None


class ManualReviewBackupItem(BaseModel):
    """Fuente E en respaldo por requerir suscripcion (no cuenta como pendiente)."""

    id: int
    title: str
    url: str = ""
    catalog_code: str = ""
    note: str = ""
    last_review: ManualReviewEntry | None = None


class ManualReviewOverview(BaseModel):
    total: int
    due: int
    up_to_date: int
    items: list[ManualReviewItem]
    in_backup: int = 0
    backup: list[ManualReviewBackupItem] = []
    outcomes: dict[str, str] = {}


class ManualReviewIn(BaseModel):
    outcome: str = Field(pattern="^(con_senales|sin_novedades|no_accesible|requiere_suscripcion)$")
    note: str = Field("", max_length=1000)
    signals: int = Field(0, ge=0, le=500)


class ManualReviewResult(BaseModel):
    id: int
    outcome: str
    outcome_label: str
    next_review_due: datetime | None = None


class SubscriptionCandidate(BaseModel):
    """Validacion anterior cuya nota menciona la suscripcion (vista previa antes de pasar a respaldo)."""

    id: int
    title: str
    audit_id: int
    at: datetime | None = None
    by: str = ""
    outcome: str = ""
    outcome_label: str = ""
    note: str = ""


class SubscriptionApplyIn(BaseModel):
    source_ids: list[int] = Field(min_length=1, max_length=500)


class SubscriptionApplyResult(BaseModel):
    applied: list[int] = []
    skipped: list[int] = []


class SourceProbeOut(BaseModel):
    source_id: int
    catalog_code: str = ""
    url: str = ""
    status: str
    http_status: int | None = None
    message: str = ""
    schema_signature: str = ""
    schema_changed: bool = False
    zero_records: bool = False
    probed_at: str = ""


class IngestHealthOut(BaseModel):
    counts: dict
    total: int = 0
    items: list[dict] = []


class CoverageOut(BaseModel):
    cycle_id: int | None = None
    cycle_code: str = ""
    contrast_sources: list[dict] = []
    cycle_size: int = 0
    contrast_captured: int = 0
    gaps: list[dict] = []
    gap_count: int = 0


class CatalogImportOut(BaseModel):
    version: str
    created: int = 0
    updated: int = 0
    retired: int = 0
    total: int = 0
    stats: dict = {}
    imported_at: str = ""
    triggered_by: str = ""


class RawPreviewOut(BaseModel):
    technology_id: int
    origin: str = ""
    connector: str = ""
    external_id: str = ""
    fetched_at: datetime | None = None
    payload: dict = {}
    finding_id: int | None = None
    source_title: str = ""


class SubmissionPublicIn(BaseModel):
    # RF02 - Requerimiento replanteado por pruebas del equipo metodológico (nov 2026)
    commercial_name: str = ""
    inn_name: str = ""
    mechanism: str = ""
    manufacturer: str = ""
    indication: str
    development_phase: str = ""
    evidence_links: list[str] = []
    has_conflict: bool = False
    conflict_statement: str = ""
    coi_accepted: bool = False
    submitter_name: str = ""
    submitter_email: str
    submitter_org: str = ""
    recaptcha_token: str = ""
    website: str = ""  # honeypot: si viene lleno, se descarta en silencio


class SubmissionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    commercial_name: str
    inn_name: str = ""
    mechanism: str = ""
    manufacturer: str = ""
    indication: str = ""
    development_phase: str = ""
    evidence_links: list[str] = []
    has_conflict: bool = False
    conflict_statement: str = ""
    submitter_name: str = ""
    submitter_email: str = ""
    submitter_org: str = ""
    status: str
    review_note: str = ""
    reviewed_by: str = ""
    reviewed_at: datetime | None = None
    technology_id: int | None = None
    created_at: datetime
    cross_check: dict | None = None
    # Radicado que recibe quien postula y con el que consulta el estado.
    tracking_code: str = ""
    reject_reason: str = ""
    reject_reason_label: str = ""
    # Dias que lleva (o llevo) en moderacion.
    waiting_days: int = 0
    # Otras postulaciones de la misma tecnologia: [{id, tracking_code, status, created_at, same_submitter}]
    duplicates: list[dict] = []


class SubmissionReviewIn(BaseModel):
    note: str = ""
    # Codigo del motivo de rechazo (solo al rechazar). Vacio = "otro": exige nota.
    reason: str = ""


class SubmissionEditIn(BaseModel):
    commercial_name: str | None = Field(None, max_length=400)
    inn_name: str | None = Field(None, max_length=400)
    mechanism: str | None = None
    manufacturer: str | None = Field(None, max_length=300)
    indication: str | None = None
    development_phase: str | None = Field(None, max_length=120)
    evidence_links: list[str] | None = None
    # Por qué se corrige (opcional): queda en el recorrido de la postulación.
    note: str = Field(default="", max_length=1000)


class SubmissionPublicAck(BaseModel):
    id: int
    status: str
    message: str
    tracking_code: str = ""


class SubmissionStatusIn(BaseModel):
    code: str
    email: str


class SubmissionStatusOut(BaseModel):
    tracking_code: str
    status: str
    status_label: str
    received_at: datetime
    resolved_at: datetime | None = None
    message: str = ""


# --------------------------------------------------------------------------- #
#  Fase 5: evaluacion temprana, Mini-HTA y revision por pares
# --------------------------------------------------------------------------- #
class EvaluationQueueItem(BaseModel):
    technology_id: int
    commercial_name: str = ""
    inn_name: str = ""
    entry_status: str = ""
    priority_points: int | None = None
    suggested_level: str = "ficha"
    suggested_level_label: str = ""
    doc_id: int | None = None
    doc_status: str = ""
    doc_status_label: str = ""
    product_level: str = ""
    completeness_pct: int = 0
    # Estado del expediente para la cola: lo que falta y quien lo tiene.
    cluster_name: str = ""
    missing_count: int = 0
    open_comments: int = 0
    reviews_done: int = 0
    reviews_pending: int = 0
    invites_expiring: int = 0
    confidential: bool = False
    version: str = ""
    updated_at: datetime | None = None
    status_since: datetime | None = None


class EvaluationDocUpdate(BaseModel):
    title: str | None = None
    product_level: str | None = None
    body: dict | None = None
    confidential: bool | None = None
    confidential_fields: list[str] | None = None


class EvaluationOpenIn(BaseModel):
    cycle_id: int
    technology_id: int
    product_level: str | None = None


class EvaluationTransitionIn(BaseModel):
    status: str
    note: str = ""


class EvaluationCoiIn(BaseModel):
    accepted: bool
    statement: str = ""
    has_conflict: bool = False


class ReviewInviteIn(BaseModel):
    kind: str = "externo"
    reviewer_name: str
    reviewer_email: str


class ReviewAssignmentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    doc_id: int
    kind: str
    reviewer_name: str
    reviewer_email: str
    expires_at: datetime | None = None
    coi_signed: bool
    coi_has_conflict: bool = False
    status: str
    submitted_at: datetime | None = None
    created_at: datetime
    first_opened_at: datetime | None = None
    decline_reason: str = ""
    declined_at: datetime | None = None


class ReviewInviteOut(BaseModel):
    assignment: ReviewAssignmentOut
    token: str | None = None
    invite_path: str = ""
    # Frente A (P3-2): resultado del envio por correo cuando hay SMTP.
    email_sent: bool = False
    email_detail: str = ""


class ReviewCommentIn(BaseModel):
    field_key: str = ""
    body: str


class ReviewDeclineIn(BaseModel):
    reason: str = Field(default="", max_length=2000)


class ReviewCommentResolveIn(BaseModel):
    note: str = Field(default="", max_length=2000)


class ReviewCommentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    doc_id: int
    assignment_id: int | None = None
    version_id: int | None = None
    field_key: str = ""
    body: str
    author: str = ""
    created_at: datetime
    resolved_at: datetime | None = None
    resolved_by: str = ""
    resolution_note: str = ""
    version_label: str = ""


class ReviewSubmitIn(BaseModel):
    verdict: str
    note: str = ""


class EvaluationVersionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    doc_id: int
    major: int
    minor: int
    status: str
    body: dict | None = None
    note: str = ""
    created_by: str = ""
    created_at: datetime
    status_label: str = ""
    # Campos cuyo texto cambio frente a la version anterior.
    changed_fields: list[str] = []


class EvaluationCompleteness(BaseModel):
    required: list[str] = []
    missing: list[str] = []
    complete: bool = False
    pct: int = 0


class EvaluationDocOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    cycle_id: int
    technology_id: int
    product_level: str
    product_level_label: str = ""
    status: str
    status_label: str = ""
    allowed_transitions: list[str] = []
    title: str = ""
    body: dict | None = None
    confidential: bool = False
    confidential_fields: list[str] = []
    version_major: int = 0
    version_minor: int = 1
    created_by: str = ""
    updated_by: str = ""
    created_at: datetime
    updated_at: datetime
    published_at: datetime | None = None
    completeness: EvaluationCompleteness | None = None
    coi_required: bool = False
    assignments: list[ReviewAssignmentOut] = []
    comments: list[ReviewCommentOut] = []
    # Frente A: motivo por el que cada transicion permitida no se puede ejecutar
    # todavia (permiso, completitud o revisores). Vacio = disponible.
    transition_hints: dict[str, str] = {}


class ReviewerAccessOut(BaseModel):
    access: str
    assignment_id: int
    doc_id: int
    title: str = ""
    product_level: str = ""
    product_level_label: str = ""
    status: str = ""
    reviewer_name: str = ""
    expires_at: datetime | None = None
    body: dict | None = None
    confidential: bool = False
    comments: list[ReviewCommentOut] = []
    field_labels: dict[str, str] = {}
    # Frente A: estado editorial y de la propia revision para guiar al revisor.
    status_label: str = ""
    assignment_status: str = ""
    submitted_at: datetime | None = None
    can_submit: bool = True
    # Portal robusto: que puede hacer el revisor y en que quedo su trabajo.
    can_comment: bool = True
    days_left: int | None = None
    version_label: str = ""
    coi_signed_at: datetime | None = None
    coi_has_conflict: bool = False
    comment_summary: dict[str, int] = {}
    # Campos que el equipo cambio despues de que el revisor entrego.
    changed_since_review: list[str] = []
    updated_since_review: bool = False
    decline_reason: str = ""
    declined_at: datetime | None = None


# --------------------------------------------------------------------------- #
#  Fase 6: tablero estrategico, ficha publica, boletines y alertas
# --------------------------------------------------------------------------- #
class StrategyDashboardOut(BaseModel):
    cycle_id: int
    cycle_code: str = ""
    cycle_status: str = ""
    funnel: dict = {}
    kpis: dict = {}
    conversion: dict = {}
    by_cluster: list[dict] = []
    by_type: list[dict] = []
    by_band: list[dict] = []
    by_phase: list[dict] = []
    ttm_scatter: list[dict] = []
    restricted: bool = False
    from_cache: bool = False
    refreshed_at: datetime | None = None
    # RF17 (frente C): resumen del TTM, umbrales vigentes y filtros efectivos.
    ttm_summary: dict = {}
    ttm_thresholds: dict = {}
    total_in_cycle: int = 0
    filters_applied: dict = {}
    # Indicadores del resumen, calidad de datos y las mismas cifras del ciclo anterior.
    summary: dict = {}
    data_quality: dict = {}
    comparison: dict | None = None
    generated_at: datetime | None = None
    # Capa restringida: solo viajan con `analytics:restricted`.
    budget_heatmap: list[dict] | None = None
    budget_items: list[dict] | None = None
    budget_unparsed: int | None = None
    comparators: list[dict] | None = None


class StrategyActivityEvent(BaseModel):
    kind: str
    label: str
    detail: str = ""
    at: str = ""
    by: str = ""


class StrategyGraphOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    cycle_id: int
    user_email: str
    title: str
    payload: dict = {}
    created_at: datetime
    updated_at: datetime


class StrategyGraphIn(BaseModel):
    cycle_id: int
    title: str = "Grafo del ciclo"
    payload: dict = {}


class PublicStatsOut(BaseModel):
    published: int = 0
    cycles: int = 0
    by_cluster: list[dict] = []
    by_type: list[dict] = []
    by_phase: list[dict] = []
    by_year: list[dict] = []
    last_published_at: datetime | None = None
    recent: list[dict] = []


class PublicFicheListItem(BaseModel):
    id: int
    doc_id: int
    title: str = ""
    commercial_name: str = ""
    inn_name: str = ""
    nct_ids: list[str] = []
    product_level: str = ""
    published_at: datetime | None = None
    development_phase: str = ""
    phase_code: str = ""
    phase_label: str = ""
    cluster_id: int | None = None
    cluster: str = ""
    tech_type_id: int | None = None
    tech_type: str = ""
    indication: str = ""


class PublicFicheOut(PublicFicheListItem):
    manufacturer: str = ""
    product_level_label: str = ""
    version_label: str = ""
    ttm_band: str = ""
    ttm_band_label: str = ""
    body: dict = {}
    field_labels: dict[str, str] = {}
    related: list[dict] = []


class BulletinOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    cycle_id: int
    title: str = ""
    status: str
    body: dict | None = None
    compiled_by: str = ""
    approved_by: str = ""
    published_at: datetime | None = None
    created_at: datetime
    updated_at: datetime | None = None
    cycle_code: str = ""


class BulletinDecisionIn(BaseModel):
    publish: bool = False


class BulletinUpdateIn(BaseModel):
    title: str | None = None
    note: str | None = None


class BulletinUnapproveIn(BaseModel):
    reason: str = ""


class BulletinHistoryEvent(BaseModel):
    kind: str
    label: str
    detail: str = ""
    at: str = ""
    by: str = ""


class BulletinDistributeIn(BaseModel):
    recipients: list[str] = Field(default_factory=list, max_length=60)


class AlertSubscriptionIn(BaseModel):
    cluster_id: int | None = None
    enabled: bool = True


class AlertSubscriptionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    user_id: int
    cluster_id: int | None = None
    enabled: bool
    created_at: datetime


class AlertEventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    kind: str
    kind_label: str = ""
    title: str
    body: str = ""
    technology_id: int | None = None
    technology_name: str = ""
    technology_status: str = ""
    cluster_id: int | None = None
    cluster_name: str = ""
    link: str = ""
    read_at: datetime | None = None
    created_at: datetime

