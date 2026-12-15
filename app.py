import os
import json
import secrets
import re
import copy
import gzip
import html
import threading
import time
import unicodedata
from io import BytesIO
from pathlib import Path
from datetime import date, datetime, timedelta, timezone
from functools import wraps
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse
from urllib.request import Request as UrlRequest, urlopen
from uuid import UUID

from dotenv import load_dotenv
from flask import Flask, flash, g, get_flashed_messages, has_request_context, redirect, render_template, request, send_file, session, url_for
from google.auth.transport.requests import Request as GoogleAuthRequest
from google.oauth2 import id_token as google_id_token
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import Flow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaIoBaseDownload, MediaIoBaseUpload
from supabase import Client, create_client
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename
from werkzeug.middleware.proxy_fix import ProxyFix
from paths import BASE_DIR, DATA_DIR, ENV_FILE, STATIC_DIR, TEMPLATES_DIR, TOKENS_DIR
from services.email_service import EmailDeliveryError, render_email_html, send_email

import whatsapp as wa

UPLOADS_DIR_ANAMNESES = DATA_DIR / "uploads" / "anamneses"


load_dotenv(ENV_FILE, override=True)


def _clear_broken_local_proxy_env() -> None:
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        value = os.getenv(key, "").strip().lower()
        if value.startswith(("http://127.0.0.1", "https://127.0.0.1", "http://localhost", "https://localhost")):
            os.environ.pop(key, None)


_clear_broken_local_proxy_env()

app = Flask(
    __name__,
    template_folder=str(TEMPLATES_DIR),
    static_folder=str(STATIC_DIR),
)


app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_port=1)
def _resolve_secret_key() -> str:

    env_key = os.getenv("FLASK_SECRET_KEY")
    if env_key:
        return env_key


    try:
        key_file = Path(DATA_DIR) / ".flask_secret_key"
        key_file.parent.mkdir(parents=True, exist_ok=True)
        existing = key_file.read_text(encoding="utf-8").strip() if key_file.exists() else ""
        if existing:
            return existing
        generated = secrets.token_hex(32)


        try:
            fd = os.open(str(key_file), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(generated)
            app.logger.warning(
                "FLASK_SECRET_KEY nao definida no ambiente. Uma chave persistente foi gerada em %s "
                "para manter as sessoes estaveis entre workers e reinicios. Defina FLASK_SECRET_KEY "
                "no ambiente de producao.", key_file,
            )
            return generated
        except FileExistsError:
            stored = key_file.read_text(encoding="utf-8").strip()
            return stored or generated
    except OSError:

        app.logger.error(
            "Nao foi possivel persistir a FLASK_SECRET_KEY em disco. Usando chave temporaria; "
            "defina FLASK_SECRET_KEY no ambiente para corrigir."
        )
        return secrets.token_hex(32)


app.config["SECRET_KEY"] = _resolve_secret_key()
app.config["MAX_CONTENT_LENGTH"] = int(os.getenv("MAX_UPLOAD_MB", "64")) * 1024 * 1024
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"

_PROD_HTTPS = (
    os.getenv("SESSION_COOKIE_SECURE", "0").strip().lower() in {"1", "true", "yes", "on"}
    or os.getenv("GOOGLE_REDIRECT_URI", "").strip().startswith("https://")
    or os.getenv("FORCE_HTTPS", "0").strip().lower() in {"1", "true", "yes", "on"}
)

app.config["SESSION_COOKIE_SECURE"] = _PROD_HTTPS


REMEMBER_LOGIN_DAYS = int(os.getenv("REMEMBER_LOGIN_DAYS", "30"))
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=max(1, REMEMBER_LOGIN_DAYS))


LOGIN_RATE_LIMIT = os.getenv("LOGIN_RATE_LIMIT", "20 per 5 minutes")
try:
    from flask_limiter import Limiter
    from flask_limiter.util import get_remote_address

    limiter = Limiter(
        key_func=get_remote_address,
        app=app,
        default_limits=[],
        storage_uri="memory://",
    )
except Exception as exc:
    limiter = None
    app.logger.warning("Flask-Limiter indisponivel; rate limiting do login desativado: %s", exc)


def _login_rate_limit(view):

    if limiter is None:
        return view
    return limiter.limit(LOGIN_RATE_LIMIT, methods=["POST"])(view)


SUPABASE_URL = os.getenv("SUPABASE_URL", "")
SUPABASE_KEY = os.getenv("SUPABASE_KEY", "")
SUPABASE_SERVICE_KEY = os.getenv("SUPABASE_SERVICE_KEY", "")

TABLE_USUARIOS = os.getenv("SUPABASE_TABLE_USUARIOS", "tb_usuario")
TABLE_ALUNOS = os.getenv("SUPABASE_TABLE_ALUNOS", "tb_aluno")
TABLE_TREINOS = os.getenv("SUPABASE_TABLE_TREINOS", "tb_treino")
TABLE_AGENDA = os.getenv("SUPABASE_TABLE_AGENDA", "tb_agenda")
TABLE_AVALIACOES = os.getenv("SUPABASE_TABLE_AVALIACOES", "tb_avaliacao")
TABLE_EXERCICIOS = os.getenv("SUPABASE_TABLE_EXERCICIOS", "tb_exercicios")
TABLE_GRUPOS_MUSCULARES = os.getenv("SUPABASE_TABLE_GRUPOS_MUSCULARES", "tb_grupo_muscular")
TABLE_MENSAGENS = os.getenv("SUPABASE_TABLE_MENSAGENS", "tb_mensagens")
TABLE_OBSERVACOES = os.getenv("SUPABASE_TABLE_OBSERVACOES", "tb_observacao")
TABLE_ANAMNESES = os.getenv("SUPABASE_TABLE_ANAMNESES", "tb_anamnese")
TABLE_PAGAMENTOS = os.getenv("SUPABASE_TABLE_PAGAMENTOS", "tb_parcela")
TABLE_PAGAMENTOS_FALLBACK = "tb_parcela"
TABLE_PLANOS = os.getenv("SUPABASE_TABLE_PLANOS", "tb_plano")
TABLE_EXECUCOES = os.getenv("SUPABASE_TABLE_EXECUCOES", "tb_execucao_treino")


FINANCEIRO_STATUS_MESSAGES = {
    "pago": "Ol\u00e1, {nome}! Passando pra agradecer pelo pagamento de {valor}. Tudo certo por aqui! Vamos juntos nessa jornada!",
    "pendente": "Ol\u00e1, {nome}! Lembrete sobre o pagamento do plano {plano} ({valor}), com vencimento em {vencimento}. Se precisar de ajuda, \u00e9 s\u00f3 me avisar!",
    "atrasado": "Ol\u00e1, {nome}! Passando para lembrar do pagamento do plano {plano} ({valor}), que venceu em {vencimento}. Se precisar ajustar alguma informa\u00e7\u00e3o ou tiver qualquer d\u00favida, pode me chamar por aqui. Estou \u00e0 disposi\u00e7\u00e3o para ajudar!",
}
FINANCEIRO_RENEWAL_MESSAGE = (
    "Ol\u00e1, {nome}! Vi que seu plano {plano} encerra em {vencimento}. "
    "Que tal renovarmos para continuar sua evolu\u00e7\u00e3o sem pausa? "
    "Se quiser, me chama por aqui que eu te ajudo com a renova\u00e7\u00e3o."
)


def _formatar_mensagem_financeira(modelo: str, **campos: Any) -> str:

    valores = {
        "nome": "",
        "valor": "o valor do seu plano",
        "vencimento": "a data combinada",
        "plano": "seu plano",
    }
    valores.update({chave: valor for chave, valor in campos.items() if valor})
    try:
        texto = modelo.format(**valores)
    except (KeyError, IndexError, ValueError):
        return modelo

    return texto.replace("Ol\u00e1, !", "Ol\u00e1!").replace("  ", " ").strip()
FINANCEIRO_RENEWAL_ALERT_DAYS = 7
FINANCEIRO_HISTORICO_INICIO = "2026-01"

BRAND_NAME = os.getenv("BRAND_NAME", "CONFIE PERSONAL")
BRAND_LOGO_URL = os.getenv("BRAND_LOGO_URL", "")
DEFAULT_PORT = int(os.getenv("PORT", "5000"))


try:
    WHATSAPP_LEMBRETE_AULA_DIAS = max(0, int(os.getenv("WHATSAPP_LEMBRETE_AULA_DIAS", "1")))
except (TypeError, ValueError):
    WHATSAPP_LEMBRETE_AULA_DIAS = 1

try:
    WHATSAPP_LEMBRETE_MENSALIDADE_DIAS = max(0, int(os.getenv("WHATSAPP_LEMBRETE_MENSALIDADE_DIAS", "3")))
except (TypeError, ValueError):
    WHATSAPP_LEMBRETE_MENSALIDADE_DIAS = 3
PUBLIC_BASE_URL = os.getenv("PUBLIC_BASE_URL", "").strip().rstrip("/")
PASSWORD_RESET_MAX_AGE_SECONDS = int(os.getenv("PASSWORD_RESET_MAX_AGE_SECONDS", "3600"))

SENHA_INICIAL_PADRAO = os.getenv("SENHA_INICIAL_PADRAO", "1111").strip() or "1111"
EMAIL_REMINDER_LOOKAHEAD_DAYS = int(os.getenv("EMAIL_REMINDER_LOOKAHEAD_DAYS", "1"))
EMAIL_REMINDER_INTERVAL_SECONDS = int(os.getenv("EMAIL_REMINDER_INTERVAL_SECONDS", "1800"))
EMAIL_REMINDER_SENT_FILE = DATA_DIR / "email_reminders_sent.json"


_DEV_BYPASS_REQUESTED = os.getenv("DEV_BYPASS_AUTH", "0").strip().lower() in {"1", "true", "yes", "on"}
_REDIRECT_URI_RAW = os.getenv("GOOGLE_REDIRECT_URI", "").strip().lower()
_IS_LOCAL_ENV = (not _REDIRECT_URI_RAW) or _REDIRECT_URI_RAW.startswith(("http://127.0.0.1", "http://localhost"))
DEV_BYPASS_AUTH = _DEV_BYPASS_REQUESTED and _IS_LOCAL_ENV
if _DEV_BYPASS_REQUESTED and not DEV_BYPASS_AUTH:
    app.logger.warning(
        "DEV_BYPASS_AUTH ignorado: ambiente nao-local (GOOGLE_REDIRECT_URI=%s). O login permanece ATIVO por seguranca.",
        _REDIRECT_URI_RAW or "(vazio)",
    )
DEV_PERSONAL_ID = "11111111-1111-1111-1111-111111111111"
DEV_ALUNO_ID = "22222222-2222-2222-2222-222222222222"
DEV_TEST_PERSONAL_ID = os.getenv("DEV_TEST_PERSONAL_ID", "").strip()
DEV_TEST_ALUNO_ID = os.getenv("DEV_TEST_ALUNO_ID", "").strip()


PLATFORM_OWNER_EMAILS = {
    email.strip().lower()
    for email in os.getenv("PLATFORM_OWNER_EMAILS", os.getenv("ALLOWED_PERSONAL_EMAILS", "")).split(",")
    if email.strip()
}
PLATFORM_OWNER_IDS = {
    owner_id.strip()
    for owner_id in os.getenv("PLATFORM_OWNER_IDS", os.getenv("ALLOWED_PERSONAL_IDS", "")).split(",")
    if owner_id.strip()
}
STUDENT_OWNER_FIELD = os.getenv("STUDENT_OWNER_FIELD", "profissional_id").strip() or "profissional_id"
GOOGLE_CLIENT_ID = os.getenv("GOOGLE_CLIENT_ID", "").strip()
GOOGLE_CLIENT_SECRET = os.getenv("GOOGLE_CLIENT_SECRET", "").strip()
GOOGLE_API_KEY = os.getenv("GOOGLE_API_KEY", "").strip()
GOOGLE_REDIRECT_URI = os.getenv("GOOGLE_REDIRECT_URI", f"http://127.0.0.1:{DEFAULT_PORT}/google-calendar/callback").strip()
if GOOGLE_REDIRECT_URI.startswith(("http://127.0.0.1", "http://localhost")):
    os.environ.setdefault("OAUTHLIB_INSECURE_TRANSPORT", "1")
os.environ.setdefault("OAUTHLIB_RELAX_TOKEN_SCOPE", "1")
GOOGLE_CALENDAR_SCOPES = [
    scope.strip()
    for scope in os.getenv("GOOGLE_CALENDAR_SCOPES", "https://www.googleapis.com/auth/calendar.readonly").split(",")
    if scope.strip()
]
GOOGLE_LOGIN_SCOPES = [
    "openid",
    "https://www.googleapis.com/auth/userinfo.email",
    "https://www.googleapis.com/auth/userinfo.profile",
]
GOOGLE_DRIVE_SCOPE = os.getenv("GOOGLE_DRIVE_SCOPE", "https://www.googleapis.com/auth/drive").strip()
GOOGLE_SCOPES = list(dict.fromkeys([*GOOGLE_LOGIN_SCOPES, *GOOGLE_CALENDAR_SCOPES, *([GOOGLE_DRIVE_SCOPE] if GOOGLE_DRIVE_SCOPE else [])]))
GOOGLE_LOGIN_AUTO_CREATE = os.getenv("GOOGLE_LOGIN_AUTO_CREATE", "false").strip().lower() in {"1", "true", "yes", "on"}
GOOGLE_LOGIN_DEFAULT_ROLE = os.getenv("GOOGLE_LOGIN_DEFAULT_ROLE", "Personal Trainer").strip() or "Personal Trainer"


GOOGLE_SERVICE_ROLES = {"personal trainer", "admin", "professor"}
GOOGLE_DRIVE_ROOT_FOLDER_NAME = os.getenv("GOOGLE_DRIVE_ROOT_FOLDER_NAME", "CONFIE Personal - Arquivos dos alunos").strip()


GOOGLE_DRIVE_OWNER_EMAIL = os.getenv("GOOGLE_DRIVE_OWNER_EMAIL", "").strip().lower()
GOOGLE_DRIVE_STUDENT_FILES_FOLDER_ID = os.getenv("GOOGLE_DRIVE_STUDENT_FILES_FOLDER_ID", "").strip()
GOOGLE_DRIVE_FOLDER_MIME = "application/vnd.google-apps.folder"
GOOGLE_DRIVE_EXPORTS = {
    "application/vnd.google-apps.document": (
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ".docx",
    ),
    "application/vnd.google-apps.spreadsheet": (
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        ".xlsx",
    ),
    "application/vnd.google-apps.presentation": (
        "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        ".pptx",
    ),
    "application/vnd.google-apps.drawing": ("application/pdf", ".pdf"),
}
GOOGLE_DRIVE_DIRECT_EXPORT_URLS = {
    "application/vnd.google-apps.document": "https://docs.google.com/document/d/{file_id}/export?format=docx",
    "application/vnd.google-apps.spreadsheet": "https://docs.google.com/spreadsheets/d/{file_id}/export?format=xlsx",
    "application/vnd.google-apps.presentation": "https://docs.google.com/presentation/d/{file_id}/export/pptx",
    "application/vnd.google-apps.drawing": "https://docs.google.com/drawings/d/{file_id}/export/pdf",
}
try:
    GOOGLE_CALENDAR_MAX_EVENTS = max(1, int(os.getenv("GOOGLE_CALENDAR_MAX_EVENTS", "100")))
except ValueError:
    GOOGLE_CALENDAR_MAX_EVENTS = 100
supabase: Optional[Client] = None
supabase_admin: Optional[Client] = None
if SUPABASE_URL and SUPABASE_KEY:
    supabase = create_client(SUPABASE_URL, SUPABASE_KEY)
if SUPABASE_URL and SUPABASE_SERVICE_KEY:
    try:
        supabase_admin = create_client(SUPABASE_URL, SUPABASE_SERVICE_KEY)
    except Exception as exc:
        app.logger.warning("SUPABASE_SERVICE_KEY invalida ou incompativel: %s", exc)
        supabase_admin = None

_LOCAL_PASSWORD_SUPPORT: Optional[bool] = None


def _ready() -> bool:
    return supabase is not None


def _client() -> Client:
    if not supabase:
        raise RuntimeError("Supabase nao configurado.")
    return supabase


def _admin_client() -> Client:
    return supabase_admin or _client()


def _csrf_token() -> str:
    token = session.get("_csrf_token")
    if not token:
        token = secrets.token_hex(32)
        session["_csrf_token"] = token
    return token


@app.context_processor
def _inject_template_helpers():
    flashed = get_flashed_messages(with_categories=True)
    success_message = next((message for category, message in flashed if category in {"success", "info"}), "")
    error_message = next((message for category, message in flashed if category == "error"), "")
    return {
        "csrf_token": _csrf_token,
        "csrf_form_token": _csrf_token,
        "current_year": datetime.now().year,
        "sucesso": success_message,
        "erro": error_message,
    }


def _require_csrf() -> Optional[str]:
    expected = session.get("_csrf_token")
    provided = request.form.get("csrf_token", "")
    if not expected or not provided or not secrets.compare_digest(expected, provided):
        return "Token de seguranca invalido. Atualize a pagina e tente novamente."
    return None


def _first(row: Dict[str, Any], *keys: str, default: Any = None) -> Any:
    for key in keys:
        if key in row and row.get(key) not in (None, ""):
            return row.get(key)
    return default


def _clean_payload(payload: Dict[str, Any]) -> Dict[str, Any]:
    clean: Dict[str, Any] = {}
    for key, value in payload.items():
        if value is None:
            continue
        if isinstance(value, str):
            value = value.strip()
            if value == "":
                continue
        clean[key] = value
    return clean


def _run_query(operation) -> Dict[str, Any]:
    if not _ready():
        return {"ok": False, "data": [], "error": "Supabase nao configurado."}
    try:
        result = operation()
        return {"ok": True, "data": result.data or [], "error": None}
    except Exception as exc:
        app.logger.exception("Erro ao consultar o Supabase")
        return {"ok": False, "data": [], "error": str(exc)}


def _request_cache(fn):
\
\
\
\
\
\
\
\

    def wrapper():
        if not has_request_context():
            return fn()
        cache = getattr(g, "_rc", None)
        if cache is None:
            cache = {}
            g._rc = cache
        key = fn.__name__
        if key not in cache:
            cache[key] = fn()
        return cache[key]
    wrapper.__name__ = fn.__name__
    wrapper.__doc__ = fn.__doc__
    return wrapper


def _request_memo(fn):
\
\
\
\
\
\
\
\

    def wrapper(*args, **kwargs):
        if not has_request_context():
            return fn(*args, **kwargs)
        cache = getattr(g, "_rc", None)
        if cache is None:
            cache = {}
            g._rc = cache
        try:
            key = (fn.__name__, args, tuple(sorted(kwargs.items())))
            hash(key)
        except TypeError:
            return fn(*args, **kwargs)
        if key in cache:
            return copy.deepcopy(cache[key])
        result = fn(*args, **kwargs)
        cache[key] = copy.deepcopy(result)
        return result
    wrapper.__name__ = fn.__name__
    wrapper.__doc__ = fn.__doc__
    return wrapper


def _invalidate_request_cache() -> None:

    _landing_plans_cache.clear()
    if has_request_context() and getattr(g, "_rc", None):
        g._rc = {}


_LANDING_PLANS_TTL_SECONDS = 300
_landing_plans_cache: Dict[str, Any] = {}


def _run_write(operation) -> Dict[str, Any]:
    result = _run_query(operation)
    _invalidate_request_cache()
    return result


def _select(
    table: str,
    *,
    filters: Optional[Dict[str, Any]] = None,
    order: Optional[str] = None,
    desc: bool = False,
    limit: Optional[int] = None,
) -> Dict[str, Any]:
    def _op():
        query = _admin_client().table(table).select("*")
        if filters:
            for key, value in filters.items():
                query = query.eq(key, value)
        if order:
            query = query.order(order, desc=desc)
        if limit:
            query = query.limit(limit)
        return query.execute()

    return _run_query(_op)


_SELECT_PAGE_SIZE = 1000
_SELECT_MAX_PAGES = 50


def _select_all(
    table: str,
    *,
    filters: Optional[Dict[str, Any]] = None,
    order: Optional[str] = None,
    desc: bool = False,
) -> Dict[str, Any]:


    todas: List[Dict[str, Any]] = []
    for pagina in range(_SELECT_MAX_PAGES):
        inicio = pagina * _SELECT_PAGE_SIZE
        fim = inicio + _SELECT_PAGE_SIZE - 1

        def _op(inicio=inicio, fim=fim):
            query = _admin_client().table(table).select("*")
            if filters:
                for key, value in filters.items():
                    query = query.eq(key, value)
            if order:
                query = query.order(order, desc=desc)
            return query.range(inicio, fim).execute()

        resultado = _run_query(_op)
        if not resultado["ok"]:


            if todas:
                return {"ok": True, "data": todas, "error": None}
            return resultado

        lote = resultado["data"] or []
        todas.extend(lote)
        if len(lote) < _SELECT_PAGE_SIZE:
            break
    else:
        app.logger.warning(
            "Tabela %s excedeu %s linhas na leitura paginada; resultado pode estar truncado.",
            table,
            _SELECT_MAX_PAGES * _SELECT_PAGE_SIZE,
        )

    return {"ok": True, "data": todas, "error": None}


def _select_one(table: str, row_id: str) -> Dict[str, Any]:
    def _op():
        return _admin_client().table(table).select("*").eq("id", row_id).limit(1).execute()

    result = _run_query(_op)
    if result["ok"]:
        result["data"] = result["data"][0] if result["data"] else None
    return result


def _select_first_by(table: str, field: str, value: Any) -> Dict[str, Any]:
    def _op():
        return _admin_client().table(table).select("*").eq(field, value).limit(1).execute()

    result = _run_query(_op)
    if result["ok"]:
        result["data"] = result["data"][0] if result["data"] else None
    return result


def _insert(table: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    payload = _clean_payload(payload)

    def _op():
        return _admin_client().table(table).insert(payload).execute()

    return _run_write(_op)


def _insert_raw(table: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    def _op():
        return _admin_client().table(table).insert(payload).execute()

    return _run_write(_op)


def _update(table: str, row_id: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    payload = _clean_payload(payload)

    def _op():
        return _admin_client().table(table).update(payload).eq("id", row_id).execute()

    return _run_write(_op)


def _update_raw(table: str, row_id: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    def _op():
        return _admin_client().table(table).update(payload).eq("id", row_id).execute()

    return _run_write(_op)


def _delete(table: str, row_id: str) -> Dict[str, Any]:
    def _op():
        return _admin_client().table(table).delete().eq("id", row_id).execute()

    return _run_write(_op)


def _delete_by(table: str, filters: Dict[str, Any]) -> Dict[str, Any]:
    def _op():
        query = _admin_client().table(table).delete()
        for key, value in filters.items():
            query = query.eq(key, value)
        return query.execute()

    return _run_write(_op)


def _missing_table_error(error: Optional[str]) -> bool:
    if not error:
        return False
    lowered = error.lower()
    return (
        "does not exist" in lowered
        or "could not find the table" in lowered
        or "pgrst205" in lowered
        or "42p01" in lowered
    )


def _message_table_error_message(error: Optional[str]) -> str:
    if _missing_table_error(error):
        return f"Tabela de mensagens nao encontrada no Supabase. Crie ou configure a tabela {TABLE_MENSAGENS} para habilitar o envio."
    if error and ("WinError 10061" in error or "ConnectError" in error or "connection" in error.lower()):
        return "Nao foi possivel conectar ao servico de mensagens agora. Tente novamente em instantes."
    return error or "Nao foi possivel enviar a mensagem."


def _anamnese_table_error_message(error: Optional[str]) -> str:
    if _missing_table_error(error):
        return f"Tabela de anamnese nao encontrada no Supabase. Execute o schema para criar {TABLE_ANAMNESES} antes de salvar."
    return error or "Nao foi possivel salvar a anamnese."


def _observacao_table_error_message(error: Optional[str]) -> str:
    if _missing_table_error(error):
        return f"Tabela de observacoes nao encontrada no Supabase. Execute o schema para criar {TABLE_OBSERVACOES} antes de salvar."
    return error or "Nao foi possivel salvar a observacao."


def _missing_column_error(error: Optional[str], column: str = "") -> bool:
    if not error:
        return False
    lowered = error.lower()
    column_match = not column or column.lower() in lowered
    return column_match and (
        "could not find" in lowered
        or "schema cache" in lowered
        or "pgrst204" in lowered
        or "42703" in lowered
    )


def _plan_table_error_message(error: Optional[str]) -> str:
    if _missing_table_error(error):
        return f"Tabela de planos nao encontrada no Supabase. Execute o schema para criar {TABLE_PLANOS}."
    if _missing_column_error(error):
        return f"Estrutura da tabela {TABLE_PLANOS} incompleta no Supabase. Execute o schema ou adicione as colunas nome, descricao, preco, duracao_dias e recorrente."
    return error or "Nao foi possivel criar o plano."


def _table_has_local_passwords() -> bool:
    global _LOCAL_PASSWORD_SUPPORT
    if _LOCAL_PASSWORD_SUPPORT is not None:
        return _LOCAL_PASSWORD_SUPPORT
    if not _ready():
        _LOCAL_PASSWORD_SUPPORT = False
        return False
    try:
        _admin_client().table(TABLE_USUARIOS).select("senha_hash").limit(1).execute()
        _LOCAL_PASSWORD_SUPPORT = True
    except Exception as exc:
        _LOCAL_PASSWORD_SUPPORT = False
        app.logger.warning("Modo de senha local indisponivel: %s", exc)
    return _LOCAL_PASSWORD_SUPPORT


def _to_float(value: Any) -> Optional[float]:
    if value in (None, ""):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _fmt_decimal(value: Any, casas: int = 2, default: str = "—") -> str:
\
\
\
\
\

    if isinstance(value, str):
        value = value.strip().replace(",", ".")
    numero = _to_float(value)
    if numero is None:
        return default
    return f"{numero:.{casas}f}".replace(".", ",")


def _altura_em_metros(valor: Any) -> Optional[float]:
\
\
\
\
\
\
\
\
\
\
\

    if isinstance(valor, str):
        valor = valor.strip().replace(",", ".")
    altura = _to_float(valor)
    if altura is None or altura <= 0:
        return None
    if altura >= 30:
        altura = altura / 100
    if 0.5 <= altura <= 2.75:
        return altura
    return None


def _to_int(value: Any) -> Optional[int]:
    if value in (None, ""):
        return None
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


DOBRAS_YMCA = ("tricipital", "suprailiaca", "abdominal", "coxa")


DOBRAS_TODAS = (
    "tricipital",
    "subscapular",
    "suprailiaca",
    "abdominal",
    "peitoral",
    "coxa",
    "perna",
)


GORDURA_RECOMENDADA_PADRAO = {"M": 15.0, "F": 23.0}


def _e_feminino(sexo: Any) -> bool:
    return (str(sexo or "")).strip().lower().startswith("f")


def _percentual_gordura_ymca(
    sexo: Any,
    idade: Any,
    dobras: Dict[str, Any],
) -> Optional[float]:
\
\
\
\
\
\
\
\
\

    valores = [_to_float(dobras.get(campo)) for campo in DOBRAS_YMCA]
    if any(valor is None for valor in valores):
        return None

    idade_num = _to_float(idade)
    if idade_num is None or idade_num <= 0:
        return None

    soma = sum(valores)
    if soma <= 0:
        return None

    if _e_feminino(sexo):
        gordura = (
            (0.29669 * soma)
            - (0.00043 * soma * soma)
            + (0.02963 * idade_num)
            + 1.4072
        )
    else:
        gordura = (
            (0.29288 * soma)
            - (0.0005 * soma * soma)
            + (0.15845 * idade_num)
            - 5.76377
        )

    if gordura <= 0 or gordura >= 100:
        return None

    return round(gordura, 2)


def _conceito_gordura(gordura: Optional[float], sexo: Any) -> str:

    if gordura is None:
        return "Não informada"
    if _e_feminino(sexo):
        faixas = ((11, "Baixo"), (17, "Ideal"), (23, "Saudável"), (29, "Sobrepeso"))
    else:
        faixas = ((7, "Baixo"), (13, "Ideal"), (19, "Saudável"), (25, "Sobrepeso"))
    for limite, conceito in faixas:
        if gordura <= limite:
            return conceito
    return "Obeso"


def _conceito_imc(imc: Optional[float]) -> str:
\
\
\
\
\

    if imc is None:
        return "Não informada"
    if imc < 18.5:
        return "Baixo peso"
    for limite, conceito in (
        (24.9, "Normal"),
        (29.9, "Sobrepeso"),
        (34.9, "Obesidade grau 1"),
        (39.9, "Obesidade grau 2"),
    ):
        if imc <= limite:
            return conceito
    return "Obesidade grau 3"


_RCQ_HOMENS = ((29, 0.83, 0.88, 0.94), (39, 0.84, 0.91, 0.96),
               (49, 0.88, 0.95, 1.00), (59, 0.90, 0.96, 1.02),
               (999, 0.91, 0.98, 1.03))
_RCQ_MULHERES = ((29, 0.71, 0.77, 0.82), (39, 0.72, 0.78, 0.84),
                 (49, 0.73, 0.79, 0.87), (59, 0.74, 0.81, 0.88),
                 (999, 0.76, 0.83, 0.90))


def _conceito_rcq(rcq: Optional[float], sexo: Any, idade: Any) -> str:

    idade_num = _to_float(idade)
    if rcq is None or idade_num is None or idade_num <= 0:
        return "—"
    tabela = _RCQ_MULHERES if _e_feminino(sexo) else _RCQ_HOMENS
    for idade_max, baixo, moderado, alto in tabela:
        if idade_num <= idade_max:
            if rcq < baixo:
                return "Baixo risco"
            if rcq <= moderado:
                return "Risco moderado"
            if rcq <= alto:
                return "Alto risco"
            return "Muito alto risco"
    return "—"


def _to_uuid_or_none(value: Any) -> Optional[str]:
    if not value:
        return None
    try:
        return str(UUID(str(value)))
    except (TypeError, ValueError):
        return None


APP_TIMEZONE = os.getenv("APP_TIMEZONE", "America/Sao_Paulo").strip() or "America/Sao_Paulo"


def _agora_local() -> datetime:
\
\
\
\
\
\

    try:
        from zoneinfo import ZoneInfo

        return datetime.now(ZoneInfo(APP_TIMEZONE)).replace(tzinfo=None)
    except Exception:
        return datetime.utcnow() - timedelta(hours=3)


def _parse_naive_iso(value: Any) -> Optional[datetime]:
\
\
\
\
\
\
\

    texto = str(value or "").strip()
    if not texto:
        return None
    texto = texto.replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(texto)
    except ValueError:
        return None
    return dt.replace(tzinfo=None)


def _hoje_local() -> date:
\
\
\
\
\
\

    return _agora_local().date()


def _fmt_date(value: Any) -> str:
    if not value:
        return ""
    text = str(value)
    for fmt in ("%Y-%m-%d", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S.%f"):
        try:
            return datetime.fromisoformat(text.replace("Z", "+00:00")).strftime("%d/%m/%Y")
        except ValueError:
            try:
                return datetime.strptime(text, fmt).strftime("%d/%m/%Y")
            except ValueError:
                continue
    return text


def _sexo_normalizado(valor: Any) -> str:

    texto = str(valor or "").strip().lower()
    if texto.startswith("f"):
        return "Feminino"
    if texto.startswith("m"):
        return "Masculino"
    return ""


def _data_iso(valor: Any) -> str:

    texto = str(valor or "").strip()[:10]
    try:
        return date.fromisoformat(texto).isoformat()
    except ValueError:
        return ""


def _idade_na_data(nascimento: Any, referencia: Any = None) -> Optional[int]:
\
\
\
\

    nascimento_iso = _data_iso(nascimento)
    if not nascimento_iso:
        return None
    nasc = date.fromisoformat(nascimento_iso)
    referencia_iso = _data_iso(referencia)
    ref = date.fromisoformat(referencia_iso) if referencia_iso else _hoje_local()
    if ref < nasc:
        return None
    return ref.year - nasc.year - ((ref.month, ref.day) < (nasc.month, nasc.day))


def _fmt_datetime(value: Any) -> str:
    if not value:
        return ""
    text = str(value)
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return dt.strftime("%d/%m/%Y %H:%M")
    except ValueError:
        return text


def _fmt_hour_range(start: Any, end: Any) -> str:
    def _hour(value: Any) -> str:
        if not value:
            return "--:--"
        text = str(value)
        try:
            return datetime.fromisoformat(text.replace("Z", "+00:00")).strftime("%H:%M")
        except ValueError:
            if "T" in text:
                return text.split("T", 1)[1][:5]
            return text[:5]

    return f"{_hour(start)} - {_hour(end)}"


def _fmt_time(value: Any) -> str:
    if not value:
        return "--:--"
    text = str(value)
    if "T" in text:
        text = text.split("T", 1)[1]
    return text[:5] if text else "--:--"


def _currency(value: Any) -> str:
    number = _to_float(value)
    if number is None:
        return "R$ 0,00"
    return f"R$ {number:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _money_to_float(value: Any) -> float:
    if value in (None, ""):
        return 0.0
    number = _to_float(value)
    if number is not None:
        return number
    text = str(value or "").replace("R$", "").strip()
    if "," in text:
        text = text.replace(".", "").replace(",", ".")
    try:
        return float(text or 0)
    except (TypeError, ValueError):
        return 0.0


VALOR_MAXIMO_LANCAMENTO = 1_000_000.0


def _money_to_float_strict(value: Any) -> tuple[Optional[float], str]:
\
\
\
\
\
\
\
\

    text = str(value or "").strip()
    if not text:
        return None, "Informe o valor do pagamento."

    limpo = text.replace("R$", "").replace(" ", "").strip()
    if "," in limpo:
        limpo = limpo.replace(".", "").replace(",", ".")


    if not re.fullmatch(r"-?\d+(\.\d+)?", limpo or ""):
        return None, f"Valor invalido: {text!r}. Use apenas numeros, ex.: 150,00."

    try:
        numero = float(limpo)
    except (TypeError, ValueError):
        return None, f"Valor invalido: {text!r}. Use apenas numeros, ex.: 150,00."

    if numero < 0:
        return None, "O valor nao pode ser negativo."
    if numero == 0:
        return None, "O valor precisa ser maior que zero."
    if numero > VALOR_MAXIMO_LANCAMENTO:
        return None, f"Valor acima do limite permitido ({_currency(VALOR_MAXIMO_LANCAMENTO)})."

    return round(numero, 2), ""


def _slug_status(value: Any) -> str:
    text = str(value or "pendente").strip().lower()
    return {
        "confirmed": "confirmado",
        "done": "concluido",
        "paid": "pago",
        "open": "disponivel",
    }.get(text, text)


def _as_bool(value: Any) -> bool:
\
\
\
\

    if isinstance(value, bool):
        return value
    if value is None:
        return False
    if isinstance(value, (int, float)):
        return value != 0
    return str(value).strip().lower() in {"true", "t", "1", "sim", "yes", "y"}


PAYMENT_STATUS_TO_DB = {"pendente": 1, "pago": 2, "atrasado": 3}
PAYMENT_STATUS_FROM_DB = {1: "pendente", 2: "pago", 3: "atrasado"}
AGENDA_META_PREFIX = "__agenda_meta__:"


def _is_uuid(value: Any) -> bool:
    if not value:
        return False
    try:
        UUID(str(value))
        return True
    except (TypeError, ValueError):
        return False


def _slug_text(value: Any) -> str:
    return str(value or "").strip().lower().replace(" ", "-").replace("_", "-")


def _payment_status_slug(value: Any) -> str:
    if isinstance(value, int):
        return PAYMENT_STATUS_FROM_DB.get(value, "pendente")
    text = str(value or "").strip()
    if text.isdigit():
        return PAYMENT_STATUS_FROM_DB.get(int(text), "pendente")
    return _slug_status(text)


def _payment_status_db(value: Any) -> int:
    return PAYMENT_STATUS_TO_DB.get(_slug_status(value), 1)


def _payment_table_candidates() -> List[str]:
    candidates = [TABLE_PAGAMENTOS, TABLE_PAGAMENTOS_FALLBACK]
    unique: List[str] = []
    for table in candidates:
        if table and table not in unique:
            unique.append(table)
    return unique


def _split_datetime_local(value: Any) -> Dict[str, str]:
    text = str(value or "").strip()
    if not text:
        return {"data": "", "hora": ""}
    try:
        parsed = datetime.fromisoformat(text)
        return {"data": parsed.date().isoformat(), "hora": parsed.time().replace(microsecond=0).isoformat()}
    except ValueError:
        if "T" in text:
            data, hora = text.split("T", 1)
            return {"data": data, "hora": hora[:8]}
        return {"data": text[:10], "hora": text[11:19] if len(text) >= 16 else ""}


def _combine_date_time(data: Any, hora: Any) -> str:
    date_part = str(data or "").strip()
    time_part = str(hora or "").strip()
    if not date_part:
        return ""
    if not time_part:
        return date_part
    return f"{date_part}T{time_part}"


def _human_status(value: Any) -> str:
    status = _slug_status(value)
    return {
        "pendente": "Pendente",
        "confirmado": "Confirmado",
        "concluido": "Concluido",
        "cancelado": "Cancelado",
        "disponivel": "Disponivel",
        "agendado": "Agendado",
        "em_andamento": "Em andamento",
        "pago": "Pago",
        "atrasado": "Atrasado",
        "arquivado": "Arquivado",
    }.get(status, str(value or "Pendente"))


def _initials(name: str) -> str:
    parts = [part for part in str(name or "").split() if part]
    if not parts:
        return "AL"
    if len(parts) == 1:
        return parts[0][:2].upper()
    return (parts[0][0] + parts[-1][0]).upper()


def _build_agenda_observacao(titulo: Any, observacoes: Any, termino_hora: Any) -> str:
    meta = {
        "titulo": str(titulo or "").strip(),
        "termino": str(termino_hora or "").strip(),
    }
    body = str(observacoes or "").strip()
    payload = AGENDA_META_PREFIX + json.dumps(meta, ensure_ascii=False)
    return f"{payload}\n{body}".strip()


def _parse_agenda_observacao(value: Any) -> Dict[str, str]:
    text = str(value or "").strip()
    if not text.startswith(AGENDA_META_PREFIX):
        return {"titulo": "", "termino": "", "observacoes": text}

    first_line, _, remainder = text.partition("\n")
    raw_meta = first_line[len(AGENDA_META_PREFIX):].strip()
    try:
        meta = json.loads(raw_meta) if raw_meta else {}
    except json.JSONDecodeError:
        meta = {}
    return {
        "titulo": str(meta.get("titulo", "")).strip(),
        "termino": str(meta.get("termino", "")).strip(),
        "observacoes": remainder.strip(),
    }


def _default_end_from_start(start_value: Any) -> str:
    text = str(start_value or "").strip()
    if not text:
        return ""
    try:
        end_dt = datetime.fromisoformat(text.replace("Z", "+00:00")).replace(second=0, microsecond=0) + timedelta(hours=1)
        return end_dt.isoformat()
    except ValueError:
        return ""


def _session_user() -> Dict[str, Any]:
    return {
        "id": session.get("user_id", ""),
        "email": session.get("user_email", ""),
        "nome": session.get("user_nome", ""),
        "tipo_conta": session.get("user_role", ""),
        "auth_user_id": session.get("auth_user_id", ""),
    }


def _set_session_user(user: Dict[str, Any]) -> None:
    session["user_id"] = user.get("id", "")
    session["user_email"] = user.get("email", "")
    session["user_nome"] = user.get("nome", "")
    session["user_role"] = user.get("tipo_conta", "")
    session["auth_user_id"] = user.get("auth_user_id", "")
    _csrf_token()
    _invalidate_request_cache()


def _clear_session() -> None:
    session.clear()
    _invalidate_request_cache()


def _google_calendar_enabled() -> bool:
    return bool(GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET and GOOGLE_REDIRECT_URI)


def _google_drive_enabled() -> bool:
    return _google_calendar_enabled() and bool(GOOGLE_DRIVE_SCOPE)


def _google_token_file(email: str) -> Path:
    safe_email = "".join(ch if ch.isalnum() else "_" for ch in (email or "user").lower())
    return TOKENS_DIR / f"google_calendar_{safe_email}.json"


def _google_client_config() -> Dict[str, Any]:
    return {
        "web": {
            "client_id": GOOGLE_CLIENT_ID,
            "client_secret": GOOGLE_CLIENT_SECRET,
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
            "auth_provider_x509_cert_url": "https://www.googleapis.com/oauth2/v1/certs",
            "redirect_uris": [GOOGLE_REDIRECT_URI],
        }
    }


def _google_oauth_flow(state: Optional[str] = None, scopes: Optional[List[str]] = None) -> Flow:
    flow = Flow.from_client_config(_google_client_config(), scopes=scopes or GOOGLE_SCOPES, state=state)
    flow.redirect_uri = GOOGLE_REDIRECT_URI
    return flow


OAUTH_STATE_DIR = DATA_DIR / ".oauth_states"
OAUTH_STATE_TTL_SECONDS = 15 * 60


def _oauth_state_path(state: str) -> Path:
    safe = re.sub(r"[^A-Za-z0-9_-]", "", str(state or ""))
    return OAUTH_STATE_DIR / f"{safe}.json"


def _cleanup_oauth_states() -> None:
    try:
        if not OAUTH_STATE_DIR.exists():
            return
        cutoff = datetime.utcnow().timestamp() - OAUTH_STATE_TTL_SECONDS
        for stale in OAUTH_STATE_DIR.glob("*.json"):
            try:
                if stale.stat().st_mtime < cutoff:
                    stale.unlink()
            except OSError:
                pass
    except OSError:
        pass


def _store_oauth_state(state: str, mode: str, next_url: str, scopes: Optional[List[str]]) -> None:
    if not state:
        return
    try:
        OAUTH_STATE_DIR.mkdir(parents=True, exist_ok=True)
        payload = {
            "mode": mode,
            "next": next_url,
            "scopes": scopes,
            "created_at": datetime.utcnow().isoformat(),
        }
        _oauth_state_path(state).write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    except OSError as exc:
        app.logger.warning("Nao foi possivel persistir o state do OAuth: %s", exc)
    _cleanup_oauth_states()


def _load_oauth_state(state: str) -> Optional[Dict[str, Any]]:
    if not state:
        return None
    path = _oauth_state_path(state)
    try:
        if not path.exists():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    created = data.get("created_at")
    try:
        if created and (datetime.utcnow() - datetime.fromisoformat(created)).total_seconds() > OAUTH_STATE_TTL_SECONDS:
            _discard_oauth_state(state)
            return None
    except (ValueError, TypeError):
        pass
    return data


def _discard_oauth_state(state: str) -> None:
    if not state:
        return
    try:
        _oauth_state_path(state).unlink()
    except OSError:
        pass


def _save_google_credentials(email: str, credentials: Credentials) -> None:
    if not email:
        return
    TOKENS_DIR.mkdir(parents=True, exist_ok=True)
    token_file = _google_token_file(email)
    token_data = json.loads(credentials.to_json())
    if not token_data.get("refresh_token") and token_file.exists():
        try:
            existing_data = json.loads(token_file.read_text(encoding="utf-8"))
            if existing_data.get("refresh_token"):
                token_data["refresh_token"] = existing_data["refresh_token"]
        except Exception as exc:
            app.logger.warning("Nao foi possivel preservar refresh_token do Google: %s", exc)
    token_file.write_text(json.dumps(token_data, ensure_ascii=False, indent=2), encoding="utf-8")


def _load_google_credentials(email: str) -> Optional[Credentials]:
    if not _google_calendar_enabled() or not email:
        return None
    token_file = _google_token_file(email)
    if not token_file.exists():
        return None
    try:
        credentials = Credentials.from_authorized_user_file(str(token_file), GOOGLE_SCOPES)
        if credentials and credentials.expired and credentials.refresh_token:
            credentials.refresh(GoogleAuthRequest())
            _save_google_credentials(email, credentials)
        return credentials if credentials and credentials.valid else None
    except Exception as exc:
        app.logger.warning("Nao foi possivel carregar token do Google Calendar: %s", exc)
        return None


def _google_credentials_have_drive_scope(credentials: Optional[Credentials]) -> bool:
    if not credentials or not GOOGLE_DRIVE_SCOPE:
        return False
    try:
        return credentials.has_scopes([GOOGLE_DRIVE_SCOPE])
    except Exception:
        return GOOGLE_DRIVE_SCOPE in set(credentials.scopes or [])


def _has_google_services_token(email: str) -> bool:

    if not email:
        return False
    creds = _load_google_credentials(email)
    if not creds or not _google_credentials_have_drive_scope(creds):
        return False
    try:
        return creds.has_scopes(GOOGLE_CALENDAR_SCOPES)
    except Exception:
        return True


def _safe_next_url(value: str, fallback: str) -> str:
    next_url = str(value or "").strip()
    if not next_url.startswith("/") or next_url.startswith("//"):
        return fallback
    return next_url


def _auth_default_url(role: str = "") -> str:
    return url_for("aluno_dashboard" if str(role).strip().lower() == "aluno" else "dashboard")


def _is_auth_entry_url(value: str) -> bool:
    path = urlparse(str(value or "")).path.rstrip("/").lower()
    auth_paths = {
        url_for("login").rstrip("/").lower(),
        "/login",
        "/login.html",
        "/cadastro",
        "/cadastro.html",
    }
    return path in auth_paths


def _clean_auth_next_url(value: str, fallback: str) -> str:
    next_url = _safe_next_url(value, fallback)
    if _is_auth_entry_url(next_url):
        return fallback
    return next_url


def _request_started_from_agenda() -> bool:
    referrer = request.referrer or ""
    if not referrer:
        return False
    parsed = urlparse(referrer)
    agenda_paths = {
        url_for("agenda").rstrip("/").lower(),
        "/agenda",
        "/agenda.html",
    }
    return parsed.path.rstrip("/").lower() in agenda_paths


def _google_connect_return_url(default_url: str = "") -> str:
    fallback = default_url or url_for("dashboard")
    explicit_next = _safe_next_url(request.args.get("next", ""), "")
    if explicit_next:
        return _clean_auth_next_url(explicit_next, fallback)
    if _request_started_from_agenda():
        return url_for("agenda")
    return fallback


def _google_user_info_from_credentials(credentials: Credentials) -> Dict[str, Any]:
    payload: Dict[str, Any] = {}
    token = getattr(credentials, "id_token", None)
    if token:
        try:
            payload = google_id_token.verify_oauth2_token(token, GoogleAuthRequest(), GOOGLE_CLIENT_ID)
        except Exception as exc:
            app.logger.warning("Nao foi possivel validar id_token do Google: %s", exc)

    if not payload and credentials.token:
        request_headers = {"Authorization": f"Bearer {credentials.token}"}
        userinfo_request = UrlRequest("https://openidconnect.googleapis.com/v1/userinfo", headers=request_headers)
        with urlopen(userinfo_request, timeout=15) as response:
            payload = json.loads(response.read().decode("utf-8"))

    email = str(payload.get("email", "")).strip().lower()
    if not email:
        raise ValueError("O Google nao retornou um email para esta conta.")
    email_verified = payload.get("email_verified", True)
    if str(email_verified).lower() in {"false", "0", "no"}:
        raise ValueError("O email desta conta Google ainda nao esta verificado.")

    return {
        "sub": str(payload.get("sub", "")),
        "email": email,
        "nome": str(payload.get("name") or payload.get("given_name") or email.split("@")[0]).strip(),
        "picture": str(payload.get("picture", "")),
    }


def _auth_user_id_para_banco(valor: Any) -> Optional[str]:
\
\
\
\
\
\
\
\
\
\
\
\
\
\
\

    return _to_uuid_or_none(valor)


def _session_payload_from_user_row(row: Dict[str, Any], google_user: Dict[str, Any]) -> Dict[str, Any]:
    email = str(_first(row, "email", default=google_user.get("email", ""))).strip().lower()
    return {
        "id": _first(row, "id", default=""),
        "auth_user_id": _first(row, "auth_user_id", default=google_user.get("sub", "")),
        "nome": _first(row, "nome", default=google_user.get("nome") or email.split("@")[0]),
        "email": email,
        "tipo_conta": _first(row, "tipo_conta", default="Personal Trainer"),
    }


def _session_payload_from_student_row(row: Dict[str, Any], google_user: Dict[str, Any]) -> Dict[str, Any]:
    email = str(_first(row, "email", default=google_user.get("email", ""))).strip().lower()
    return {
        "id": _first(row, "id", default=""),
        "auth_user_id": google_user.get("sub", ""),
        "nome": _first(row, "nome", default=google_user.get("nome") or email.split("@")[0]),
        "email": email,
        "tipo_conta": "Aluno",
    }


def _google_login_session_payload(google_user: Dict[str, Any]) -> Dict[str, Any]:
    email = str(google_user.get("email", "")).strip().lower()
    if not email:
        return {"ok": False, "error": "O Google nao retornou um email valido."}
    if not _ready():
        return {"ok": False, "error": "Supabase nao configurado neste computador."}

    user_result = _find_user_by_email(email)
    if user_result["ok"] and user_result["data"]:
        row = user_result["data"]
        if not _can_access_personal_area(row):
            return {"ok": False, "error": _personal_access_message(row)}
        return {"ok": True, "user": _session_payload_from_user_row(row, google_user)}

    student_result = _select_first_by(TABLE_ALUNOS, "email", email)
    if student_result["ok"] and student_result["data"]:
        return {"ok": True, "user": _session_payload_from_student_row(student_result["data"], google_user)}

    if GOOGLE_LOGIN_AUTO_CREATE:
        payload = {
            "nome": google_user.get("nome") or email.split("@")[0],
            "email": email,
            "tipo_conta": GOOGLE_LOGIN_DEFAULT_ROLE,
        }
        auth_user_id = _auth_user_id_para_banco(google_user.get("sub"))
        if auth_user_id:
            payload["auth_user_id"] = auth_user_id
        _apply_signup_approval_fields(payload)
        created = _insert(TABLE_USUARIOS, payload)
        if created["ok"]:
            row = created["data"][0] if isinstance(created.get("data"), list) and created["data"] else payload
            if not _can_access_personal_area(row):
                return {"ok": False, "error": _personal_access_message(row)}
            return {"ok": True, "user": _session_payload_from_user_row(row, google_user)}
        return {"ok": False, "error": _auth_write_error_message(created.get("error"))}

    return {
        "ok": False,
        "error": "Este email Google ainda nao esta cadastrado no CONFIE Personal.",
    }


def _delete_google_credentials(email: str) -> None:
    if not email:
        return
    token_file = _google_token_file(email)
    if token_file.exists():
        token_file.unlink()


def _google_event_dt(value: str) -> Optional[datetime]:
    if not value:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        if text.endswith("Z"):
            text = text.replace("Z", "+00:00")
        return datetime.fromisoformat(text)
    except ValueError:
        try:
            return datetime.strptime(text, "%Y-%m-%d")
        except ValueError:
            return None


def _fmt_google_event_label(start_value: str, end_value: str) -> str:
    start_dt = _google_event_dt(start_value)
    end_dt = _google_event_dt(end_value)
    if not start_dt:
        return "Horario nao informado"
    if "T" not in str(start_value):
        return f"{start_dt.strftime('%d/%m/%Y')} (dia todo)"
    if end_dt:
        return f"{start_dt.strftime('%d/%m/%Y %H:%M')} - {end_dt.strftime('%H:%M')}"
    return start_dt.strftime("%d/%m/%Y %H:%M")


def _google_calendar_context() -> Dict[str, Any]:
    current = _session_user()
    email = current.get("email", "")
    base_context = {
        "enabled": _google_calendar_enabled(),
        "connected": False,
        "events": [],
        "calendar_count": 0,
        "error": "",
        "connect_url": url_for("google_calendar_connect"),
        "disconnect_url": url_for("google_calendar_disconnect"),
    }
    if not base_context["enabled"]:
        base_context["error"] = "Configure GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET e GOOGLE_REDIRECT_URI para conectar o Google Calendar."
        return base_context

    credentials = _load_google_credentials(email)
    if not credentials:
        return base_context

    try:
        service = build("calendar", "v3", credentials=credentials, cache_discovery=False)
        calendar_items: List[Dict[str, Any]] = []
        page_token = None
        while True:
            response = service.calendarList().list(pageToken=page_token).execute()
            calendar_items.extend(response.get("items", []))
            page_token = response.get("nextPageToken")
            if not page_token:
                break

        now = datetime.utcnow().isoformat() + "Z"
        collected_events: List[Dict[str, Any]] = []
        for calendar_item in calendar_items:
            calendar_id = calendar_item.get("id")
            if not calendar_id:
                continue
            events_response = service.events().list(
                calendarId=calendar_id,
                timeMin=now,
                singleEvents=True,
                orderBy="startTime",
                maxResults=min(GOOGLE_CALENDAR_MAX_EVENTS, 50),
            ).execute()
            calendar_name = calendar_item.get("summaryOverride") or calendar_item.get("summary") or "Google Calendar"
            for event in events_response.get("items", []):
                start_value = event.get("start", {}).get("dateTime") or event.get("start", {}).get("date") or ""
                end_value = event.get("end", {}).get("dateTime") or event.get("end", {}).get("date") or ""
                sort_dt = _google_event_dt(start_value) or datetime.max
                collected_events.append(
                    {
                        "id": event.get("id", ""),
                        "titulo": event.get("summary") or "Evento sem titulo",
                        "calendar_nome": calendar_name,
                        "intervalo": _fmt_google_event_label(start_value, end_value),
                        "local": event.get("location", ""),
                        "descricao": event.get("description", ""),
                        "link": event.get("htmlLink", ""),
                        "organizador": event.get("organizer", {}).get("displayName") or event.get("organizer", {}).get("email", ""),
                        "status": event.get("status", "confirmed"),
                        "status_classe": "cancelado" if event.get("status") == "cancelled" else "confirmado",
                        "sort_dt": sort_dt,
                    }
                )

        collected_events.sort(key=lambda item: item["sort_dt"])
        for event in collected_events:
            event.pop("sort_dt", None)

        base_context.update(
            {
                "connected": True,
                "events": collected_events[:GOOGLE_CALENDAR_MAX_EVENTS],
                "calendar_count": len(calendar_items),
            }
        )
        return base_context
    except HttpError as exc:
        base_context["error"] = f"Falha ao consultar o Google Calendar: {exc}"
        return base_context
    except Exception as exc:
        app.logger.exception("Erro ao carregar eventos do Google Calendar")
        base_context["error"] = f"Nao foi possivel carregar os eventos do Google Calendar: {exc}"
        return base_context


def _drive_query_text(value: str) -> str:
    return str(value or "").replace("\\", "\\\\").replace("'", "\\'")


def _normalize_folder_name(name: str) -> str:
\
\

    import unicodedata as _ud
    nfkd = _ud.normalize("NFKD", str(name or ""))
    ascii_name = "".join(c for c in nfkd if not _ud.combining(c))
    return " ".join(ascii_name.split()).strip().lower()


def _name_match_score(nome_aluno: str, nome_pasta: str) -> int:
\
\
\
\

    ta = _normalize_folder_name(nome_aluno).split()
    tb = _normalize_folder_name(nome_pasta).split()
    if not ta or not tb:
        return 0
    if ta == tb:
        return 1000

    if ta[0] != tb[0]:
        return 0
    sa, sb = set(ta), set(tb)
    intersecao = sa & sb
    if sa.issubset(sb) or sb.issubset(sa):
        return 100 + len(intersecao)
    if len(intersecao) >= 2:
        return 50 + len(intersecao)
    return 10


def _drive_find_folder_fuzzy(service: Any, name: str, parent_id: str) -> str:
\
\

    target = _normalize_folder_name(name)
    if not target or not parent_id:
        return ""
    try:
        response = service.files().list(
            q=f"mimeType = '{GOOGLE_DRIVE_FOLDER_MIME}' and trashed = false and '{_drive_query_text(parent_id)}' in parents",
            spaces="drive",
            fields="files(id, name)",
            pageSize=200,
            supportsAllDrives=True,
            includeItemsFromAllDrives=True,
        ).execute()
        melhor_id = ""
        melhor_score = 0
        for folder in response.get("files", []):
            score = _name_match_score(name, folder.get("name", ""))
            if score > melhor_score:
                melhor_score = score
                melhor_id = folder["id"]
        if melhor_score >= 50:
            return melhor_id
    except Exception as exc:
        app.logger.warning("_drive_find_folder_fuzzy: erro ao listar subpastas: %s", exc)
    return ""


def _student_drive_links_file() -> Path:
    return DATA_DIR / ".student_drive_folders.json"


def _student_drive_files_cache_file() -> Path:
    return DATA_DIR / ".student_drive_files_cache.json"


def _load_student_drive_links() -> Dict[str, str]:
    links_file = _student_drive_links_file()
    if not links_file.exists():
        return {}
    try:
        data = json.loads(links_file.read_text(encoding="utf-8"))
        return {str(key): str(value) for key, value in data.items() if value}
    except Exception as exc:
        app.logger.warning("Nao foi possivel carregar vinculos de pastas do Drive: %s", exc)
        return {}


def _save_student_drive_links(links: Dict[str, str]) -> None:
    links_file = _student_drive_links_file()
    links_file.write_text(json.dumps(links, ensure_ascii=False, indent=2), encoding="utf-8")


def _load_student_drive_files_cache() -> Dict[str, Any]:
    cache_file = _student_drive_files_cache_file()
    if not cache_file.exists():
        return {"updated_at": "", "folders": {}}
    try:
        data = json.loads(cache_file.read_text(encoding="utf-8"))
        folders = data.get("folders", {})
        return {
            "updated_at": str(data.get("updated_at", "")),
            "folders": folders if isinstance(folders, dict) else {},
        }
    except Exception as exc:
        app.logger.warning("Nao foi possivel carregar cache de arquivos do Drive: %s", exc)
        return {"updated_at": "", "folders": {}}


def _save_student_drive_files_cache(cache: Dict[str, Any]) -> None:
    cache_file = _student_drive_files_cache_file()
    cache_file.write_text(json.dumps(cache, ensure_ascii=False, indent=2), encoding="utf-8")


def _cache_drive_folder_files(folder_id: str, files: List[Dict[str, Any]], *, preserve_missing_external: bool = True) -> None:
    if not folder_id:
        return
    cache = _load_student_drive_files_cache()
    folders = cache.setdefault("folders", {})
    existing_files = folders.setdefault(str(folder_id), [])
    existing_by_id = {
        str(item.get("id", "")): item
        for item in existing_files
        if isinstance(item, dict) and item.get("id")
    }
    merged_files = []
    seen_ids = set()
    for item in files:
        if not item.get("id"):
            continue
        normalized = {
            "id": item.get("id", ""),
            "name": item.get("name") or item.get("title") or "Arquivo",
            "mimeType": item.get("mimeType") or item.get("mime_type") or "",
            "size": item.get("size", ""),
            "createdTime": item.get("createdTime") or item.get("created_time") or "",
            "modifiedTime": item.get("modifiedTime") or item.get("modified_time") or "",
            "webViewLink": item.get("webViewLink") or item.get("url") or "",
            "webContentLink": item.get("webContentLink") or "",
        }
        existing = existing_by_id.get(str(normalized["id"]), {})
        if isinstance(existing, dict) and existing.get("cacheSource"):
            normalized["cacheSource"] = existing.get("cacheSource")
        seen_ids.add(str(normalized["id"]))
        merged_files.append(normalized)
    for file_id, item in existing_by_id.items():
        if file_id not in seen_ids and preserve_missing_external and not _drive_cache_item_uploaded_by_site(item):
            merged_files.append(item)
    folders[str(folder_id)] = merged_files
    cache["updated_at"] = datetime.utcnow().isoformat()
    _save_student_drive_files_cache(cache)


def _upsert_cached_drive_file(folder_id: str, item: Dict[str, Any]) -> None:
    if not folder_id or not item.get("id"):
        return
    cache = _load_student_drive_files_cache()
    folders = cache.setdefault("folders", {})
    files = folders.setdefault(str(folder_id), [])
    normalized = {
        "id": item.get("id", ""),
        "name": item.get("name") or item.get("title") or "Arquivo",
        "mimeType": item.get("mimeType") or item.get("mime_type") or "",
        "size": item.get("size", ""),
        "createdTime": item.get("createdTime") or item.get("created_time") or datetime.utcnow().isoformat(),
        "modifiedTime": item.get("modifiedTime") or item.get("modified_time") or datetime.utcnow().isoformat(),
        "webViewLink": item.get("webViewLink") or item.get("url") or "",
        "webContentLink": item.get("webContentLink") or "",
        "cacheSource": item.get("cacheSource") or "site_upload",
    }
    updated = False
    for index, existing in enumerate(files):
        if isinstance(existing, dict) and str(existing.get("id", "")) == str(normalized["id"]):
            files[index] = normalized
            updated = True
            break
    if not updated:
        files.insert(0, normalized)
    cache["updated_at"] = datetime.utcnow().isoformat()
    _save_student_drive_files_cache(cache)


def _remove_cached_drive_file(file_id: str) -> bool:
    if not file_id:
        return False
    cache = _load_student_drive_files_cache()
    folders = cache.setdefault("folders", {})
    removed = False
    for folder_id, files in list(folders.items()):
        if not isinstance(files, list):
            continue
        filtered_files = [
            item
            for item in files
            if not (isinstance(item, dict) and str(item.get("id", "")) == str(file_id))
        ]
        if len(filtered_files) != len(files):
            folders[folder_id] = filtered_files
            removed = True
    if removed:
        cache["updated_at"] = datetime.utcnow().isoformat()
        _save_student_drive_files_cache(cache)
    return removed


def _drive_cache_item_uploaded_by_site(item: Dict[str, Any]) -> bool:
    if not isinstance(item, dict):
        return False
    if item.get("cacheSource") == "site_upload":
        return True
    web_content_link = str(item.get("webContentLink", ""))
    return "drive.google.com/uc" in web_content_link or "export=download" in web_content_link


def _student_drive_folder_id(aluno_id: str) -> str:
\
\

    if _ready() and aluno_id:
        try:
            result = _admin_client().table(TABLE_ALUNOS).select("drive_folder_id").eq("id", aluno_id).limit(1).execute()
            if result.data:
                folder_id = (result.data[0] or {}).get("drive_folder_id", "")
                if folder_id:
                    return str(folder_id)
        except Exception:
            pass
    return _load_student_drive_links().get(str(aluno_id), "")


def _set_student_drive_folder_id(aluno_id: str, folder_id: str) -> None:

    links = _load_student_drive_links()
    links[str(aluno_id)] = folder_id
    _save_student_drive_links(links)

    if _ready() and aluno_id:
        try:
            _admin_client().table(TABLE_ALUNOS).update({"drive_folder_id": folder_id}).eq("id", aluno_id).execute()
            _invalidate_request_cache()
        except Exception as exc:
            app.logger.warning("Nao foi possivel salvar drive_folder_id no Supabase (coluna pode nao existir): %s", exc)


def _delete_student_drive_folder_id(aluno_id: str) -> None:
    links = _load_student_drive_links()
    links.pop(str(aluno_id), None)
    _save_student_drive_links(links)


def _drive_folder_id_from_input(value: str) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    patterns = [
        r"/folders/([A-Za-z0-9_-]+)",
        r"[?&]id=([A-Za-z0-9_-]+)",
        r"^([A-Za-z0-9_-]{10,})$",
    ]
    for pattern in patterns:
        match = re.search(pattern, text)
        if match:
            return match.group(1)
    return ""


def _drive_student_folder_name(aluno: Dict[str, Any]) -> str:

    return str(_first(aluno, "id", default="sem-id"))


def _drive_service_from_current_user() -> Dict[str, Any]:
    current = _session_user()
    current_email = str(current.get("email", "") or "").strip()


    credentials = None
    if current_email:
        own = _load_google_credentials(current_email)
        if own and _google_credentials_have_drive_scope(own):
            credentials = own


    if credentials is None:
        eh_personal = bool(_current_personal_id())
        drive_email = current_email if eh_personal else (GOOGLE_DRIVE_OWNER_EMAIL or current_email)
        credentials = _load_google_credentials(drive_email)
    context = {
        "enabled": _google_drive_enabled(),
        "connected": bool(credentials),
        "has_drive_scope": _google_credentials_have_drive_scope(credentials),
        "can_upload": False,
        "auth_mode": "oauth",
        "service": None,
        "error": "",
    }
    if not context["enabled"]:
        context["error"] = "Configure GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET e GOOGLE_REDIRECT_URI para conectar o Google Drive."
        return context
    if not credentials:
        context["error"] = "Conecte sua conta Google para liberar o Drive."
        return context


    try:
        context["service"] = build(
            "drive",
            "v3",
            credentials=credentials,
            developerKey=GOOGLE_API_KEY or None,
            cache_discovery=False,
        )
        context["can_upload"] = True
        context["has_drive_scope"] = True
    except Exception as exc:
        context["error"] = f"Nao foi possivel iniciar o Google Drive: {exc}"
    return context


def _drive_service_from_api_key() -> Dict[str, Any]:
    context = {
        "enabled": bool(GOOGLE_API_KEY),
        "connected": False,
        "has_drive_scope": False,
        "can_upload": False,
        "auth_mode": "api_key",
        "service": None,
        "error": "",
    }
    if not GOOGLE_API_KEY:
        context["error"] = "Configure GOOGLE_API_KEY para listar pastas compartilhadas do Google Drive."
        return context
    try:
        context["service"] = build(
            "drive",
            "v3",
            developerKey=GOOGLE_API_KEY,
            cache_discovery=False,
        )
    except Exception as exc:
        context["error"] = f"Nao foi possivel iniciar leitura publica do Google Drive: {exc}"
    return context


def _drive_read_service_from_current_user() -> Dict[str, Any]:
    drive = _drive_service_from_current_user()
    if drive["service"]:
        return drive
    public_drive = _drive_service_from_api_key()
    if public_drive["service"]:
        public_drive["oauth_error"] = drive.get("error", "")
        return public_drive
    return drive


def _drive_find_folder(service: Any, name: str, parent_id: Optional[str] = None) -> str:
    escaped_name = _drive_query_text(name)
    query_parts = [
        f"mimeType = '{GOOGLE_DRIVE_FOLDER_MIME}'",
        "trashed = false",
        f"name = '{escaped_name}'",
    ]
    if parent_id:
        query_parts.append(f"'{_drive_query_text(parent_id)}' in parents")
    response = service.files().list(
        q=" and ".join(query_parts),
        spaces="drive",
        fields="files(id, name)",
        pageSize=1,
        supportsAllDrives=True,
        includeItemsFromAllDrives=True,
    ).execute()
    folders = response.get("files", [])
    if folders:
        return folders[0]["id"]
    return ""


def _drive_get_or_create_folder(service: Any, name: str, parent_id: Optional[str] = None) -> str:
    folder_id = _drive_find_folder(service, name, parent_id)
    if folder_id:
        return folder_id
    metadata = {"name": name, "mimeType": "application/vnd.google-apps.folder"}
    if parent_id:
        metadata["parents"] = [parent_id]
    folder = service.files().create(body=metadata, fields="id").execute()
    return folder["id"]


def _drive_root_folder_id(service: Any) -> str:
    if GOOGLE_DRIVE_STUDENT_FILES_FOLDER_ID:
        return GOOGLE_DRIVE_STUDENT_FILES_FOLDER_ID
    return _drive_get_or_create_folder(service, GOOGLE_DRIVE_ROOT_FOLDER_NAME or "CONFIE Personal - Arquivos dos alunos")


def _drive_folder_has_files(service: Any, folder_id: str) -> bool:

    try:
        resp = service.files().list(
            q=f"'{_drive_query_text(folder_id)}' in parents and trashed = false",
            spaces="drive", fields="files(id)", pageSize=1,
            supportsAllDrives=True, includeItemsFromAllDrives=True,
        ).execute()
        return len(resp.get("files", [])) > 0
    except Exception:
        return False


def _drive_student_folder_id(service: Any, aluno: Dict[str, Any]) -> str:
\
\
\
\
\
\
\
\
\
\
\

    aluno_id = str(_first(aluno, "id", default=""))


    cached = _student_drive_folder_id(aluno_id)
    if cached:
        return cached

    nome = _first(aluno, "nome", default="")
    root_id = _drive_root_folder_id(service)


    legacy_folder = ""
    for grupo in ["ON LINE", "INATIVOS", "ATIVOS"]:
        grupo_folder = (
            _drive_find_folder(service, grupo, root_id)
            or _drive_find_folder(service, grupo, "root")
            or _drive_find_folder(service, grupo)
        )
        if not grupo_folder:
            continue
        old_folder = _drive_find_folder_fuzzy(service, nome, grupo_folder)
        if old_folder:
            legacy_folder = old_folder
            break

    folder_id = ""


    if legacy_folder and _drive_folder_has_files(service, legacy_folder):
        folder_id = legacy_folder


    if not folder_id:
        uuid_folder = _drive_find_folder(service, aluno_id, root_id)
        if uuid_folder:
            folder_id = uuid_folder


    if not folder_id and legacy_folder:
        folder_id = legacy_folder


    if not folder_id:
        global_folder = _drive_find_student_folder_global(service, nome)
        if global_folder:
            folder_id = global_folder


    if not folder_id:
        folder_id = _drive_get_or_create_folder(service, aluno_id, root_id)


    if folder_id and aluno_id:
        _set_student_drive_folder_id(aluno_id, folder_id)

    return folder_id


def _drive_find_student_folder_global(service: Any, nome: str) -> str:
\
\
\

    if not nome:
        return ""
    target = _normalize_folder_name(nome)
    escaped = _drive_query_text(nome)
    try:
        response = service.files().list(
            q=f"mimeType = '{GOOGLE_DRIVE_FOLDER_MIME}' and trashed = false and name = '{escaped}'",
            spaces="drive",
            fields="files(id, name)",
            pageSize=10,
            supportsAllDrives=True,
            includeItemsFromAllDrives=True,
        ).execute()
        for f in response.get("files", []):
            if _normalize_folder_name(f.get("name", "")) == target:
                return f["id"]
    except Exception as exc:
        app.logger.warning("_drive_find_student_folder_global: %s", exc)
    return ""


STATUS_DRIVE_GROUP = {
    "ativo": "ATIVOS",
    "inativo": "INATIVOS",
    "online": "ON LINE",
}


def _drive_resolve_student_folder_no_cache(service: Any, aluno: Dict[str, Any]) -> str:
\

    aluno_id = str(_first(aluno, "id", default=""))
    nome = _first(aluno, "nome", default="")
    root_id = _drive_root_folder_id(service)
    for grupo in ["ON LINE", "INATIVOS", "ATIVOS"]:
        grupo_folder = (
            _drive_find_folder(service, grupo, root_id)
            or _drive_find_folder(service, grupo, "root")
            or _drive_find_folder(service, grupo)
        )
        if not grupo_folder:
            continue
        old_folder = _drive_find_folder_fuzzy(service, nome, grupo_folder)
        if old_folder:
            return old_folder
    uuid_folder = _drive_find_folder(service, aluno_id, root_id)
    if uuid_folder:
        return uuid_folder
    return _drive_find_student_folder_global(service, nome)


def _drive_find_existing_student_folder(service: Any, aluno: Dict[str, Any]) -> str:

    cached = _student_drive_folder_id(str(_first(aluno, "id", default="")))
    if cached:
        return cached
    return _drive_resolve_student_folder_no_cache(service, aluno)


def _drive_group_folder_id(service: Any, grupo: str) -> str:

    root_id = _drive_root_folder_id(service)
    existing = (
        _drive_find_folder(service, grupo, root_id)
        or _drive_find_folder(service, grupo, "root")
        or _drive_find_folder(service, grupo)
    )
    if existing:
        return existing
    return _drive_get_or_create_folder(service, grupo, root_id)


def _drive_move_student_to_status(aluno: Dict[str, Any], status: str) -> Dict[str, Any]:
\
\

    grupo = STATUS_DRIVE_GROUP.get(_slug_status(status))
    if not grupo:
        return {"ok": False, "moved": False, "error": "Status sem pasta correspondente."}
    drive = _drive_service_from_current_user()
    service = drive.get("service")
    if not service:
        return {"ok": False, "moved": False, "error": drive.get("error") or "Google Drive nao conectado."}
    try:
        folder_id = _drive_find_existing_student_folder(service, aluno)
        if not folder_id:
            return {"ok": True, "moved": False, "error": "Aluno ainda nao possui pasta no Drive."}
        target_group = _drive_group_folder_id(service, grupo)
        if not target_group:
            return {"ok": False, "moved": False, "error": f"Nao foi possivel localizar a pasta {grupo}."}
        meta = service.files().get(
            fileId=folder_id, fields="parents", supportsAllDrives=True
        ).execute()
        parents = meta.get("parents", []) or []
        aluno_id = str(_first(aluno, "id", default=""))
        if target_group in parents:
            if aluno_id:
                _set_student_drive_folder_id(aluno_id, folder_id)
            return {"ok": True, "moved": False, "error": ""}
        service.files().update(
            fileId=folder_id,
            addParents=target_group,
            removeParents=",".join(parents) if parents else None,
            fields="id, parents",
            supportsAllDrives=True,
        ).execute()
        if aluno_id:
            _set_student_drive_folder_id(aluno_id, folder_id)
        return {"ok": True, "moved": True, "error": ""}
    except Exception as exc:
        app.logger.warning("_drive_move_student_to_status falhou: %s", exc)
        return {"ok": False, "moved": False, "error": str(exc)}


def _drive_student_named_folder_id(service: Any, aluno: Dict[str, Any], folder_name: str) -> str:
    return _drive_get_or_create_folder(service, folder_name, _drive_student_folder_id(service, aluno))


def _drive_file_open_url(item: Dict[str, Any]) -> str:
    file_id = item.get("id", "")
    mime_type = item.get("mimeType") or item.get("mime_type") or ""
    if item.get("webViewLink") or item.get("url"):
        return item.get("webViewLink") or item.get("url")
    if mime_type == GOOGLE_DRIVE_FOLDER_MIME:
        return f"https://drive.google.com/drive/folders/{file_id}"
    return f"https://drive.google.com/file/d/{file_id}/view"


def _drive_public_download_url(item: Dict[str, Any]) -> str:
    file_id = item.get("id", "")
    mime_type = item.get("mimeType") or item.get("mime_type") or ""
    if mime_type == GOOGLE_DRIVE_FOLDER_MIME:
        return _drive_file_open_url(item)
    export_url = GOOGLE_DRIVE_DIRECT_EXPORT_URLS.get(mime_type)
    if export_url:
        return export_url.format(file_id=file_id)
    return item.get("webContentLink") or f"https://drive.google.com/uc?export=download&id={file_id}"


def _drive_enrich_file_item(item: Dict[str, Any], download_endpoint: str, *, prefer_direct: bool = False) -> Dict[str, Any]:
    enriched = dict(item)
    enriched["name"] = enriched.get("name") or enriched.get("title") or "Arquivo"
    enriched["mimeType"] = enriched.get("mimeType") or enriched.get("mime_type") or ""
    enriched["createdTime"] = enriched.get("createdTime") or enriched.get("created_time") or ""
    enriched["modifiedTime"] = enriched.get("modifiedTime") or enriched.get("modified_time") or ""
    enriched["is_folder"] = enriched.get("mimeType") == GOOGLE_DRIVE_FOLDER_MIME
    enriched["open_url"] = _drive_file_open_url(enriched)
    if enriched["is_folder"]:
        enriched["download_url"] = enriched["open_url"]
    elif prefer_direct:
        enriched["download_url"] = _drive_public_download_url(enriched)
    else:
        enriched["download_url"] = url_for(download_endpoint, file_id=enriched.get("id", ""))
    enriched["download_label"] = "Abrir" if enriched["is_folder"] else "Baixar"
    return enriched


def _drive_cached_files_from_folder(folder_id: str, download_endpoint: str, *, prefer_direct: bool = True) -> List[Dict[str, Any]]:
    cache = _load_student_drive_files_cache()
    raw_files = cache.get("folders", {}).get(str(folder_id), [])
    if not isinstance(raw_files, list):
        return []
    return [
        _drive_enrich_file_item(item, download_endpoint, prefer_direct=prefer_direct)
        for item in raw_files
        if isinstance(item, dict) and item.get("id")
    ]


def _find_cached_drive_file(file_id: str) -> Optional[Dict[str, Any]]:
    cache = _load_student_drive_files_cache()
    for files in cache.get("folders", {}).values():
        if not isinstance(files, list):
            continue
        for item in files:
            if isinstance(item, dict) and str(item.get("id", "")) == str(file_id):
                return item
    return None


def _drive_files_from_folder(
    service: Any,
    folder_id: str,
    download_endpoint: str,
    *,
    prefer_direct: bool = False,
    preserve_missing_external: bool = True,
) -> List[Dict[str, Any]]:
    response = service.files().list(
        q=f"'{_drive_query_text(folder_id)}' in parents and trashed = false",
        spaces="drive",
        fields="files(id, name, mimeType, size, createdTime, modifiedTime, webViewLink, webContentLink)",
        orderBy="modifiedTime desc",
        pageSize=100,
        supportsAllDrives=True,
        includeItemsFromAllDrives=True,
    ).execute()
    raw_files = response.get("files", [])
    _cache_drive_folder_files(folder_id, raw_files, preserve_missing_external=preserve_missing_external)
    cached_files = _drive_cached_files_from_folder(folder_id, download_endpoint, prefer_direct=prefer_direct)
    return cached_files or [_drive_enrich_file_item(item, download_endpoint, prefer_direct=prefer_direct) for item in raw_files]


def _drive_files_for_student(service: Any, aluno: Dict[str, Any], *, prefer_direct: bool = False) -> List[Dict[str, Any]]:
    aluno_id = str(_first(aluno, "id", default=""))
    folder_id = _drive_find_existing_student_folder(service, aluno)
    files: List[Dict[str, Any]] = []
    if folder_id:
        files = _drive_files_from_folder(
            service,
            folder_id,
            "baixar_arquivo_anamnese",
            prefer_direct=prefer_direct,
            preserve_missing_external=prefer_direct,
        )


    if not files:
        alt = _drive_resolve_student_folder_no_cache(service, aluno)
        if alt and alt != folder_id:
            alt_files = _drive_files_from_folder(
                service,
                alt,
                "baixar_arquivo_anamnese",
                prefer_direct=prefer_direct,
                preserve_missing_external=prefer_direct,
            )
            if alt_files:
                if aluno_id:
                    _set_student_drive_folder_id(aluno_id, alt)
                return alt_files
    return files


def _drive_cached_files_for_student(aluno: Dict[str, Any]) -> List[Dict[str, Any]]:
    folder_id = _student_drive_folder_id(_first(aluno, "id", default=""))
    if not folder_id:
        return []
    return _drive_cached_files_from_folder(folder_id, "baixar_arquivo_anamnese")


def _drive_assessment_photo_folder_id(service: Any, aluno: Dict[str, Any]) -> str:
    return _drive_student_named_folder_id(service, aluno, "Fotos da avaliacao fisica")


def _drive_assessment_photos_for_student(service: Any, aluno: Dict[str, Any], *, create_missing: bool = True) -> List[Dict[str, Any]]:
    if create_missing:
        folder_id = _drive_assessment_photo_folder_id(service, aluno)
    else:
        linked_folder_id = _student_drive_folder_id(_first(aluno, "id", default=""))
        if not linked_folder_id:
            return []
        folder_id = _drive_find_folder(service, "Fotos da avaliacao fisica", linked_folder_id) or linked_folder_id
    return _drive_files_from_folder(
        service,
        folder_id,
        "baixar_foto_avaliacao",
        prefer_direct=not create_missing,
        preserve_missing_external=not create_missing,
    )


def _drive_cached_assessment_photos_for_student(aluno: Dict[str, Any]) -> List[Dict[str, Any]]:
    folder_id = _student_drive_folder_id(_first(aluno, "id", default=""))
    if not folder_id:
        return []
    return _drive_cached_files_from_folder(folder_id, "baixar_foto_avaliacao")


def _drive_download_name(name: str, extension: str) -> str:
    safe_name = name or "arquivo"
    if extension and not safe_name.lower().endswith(extension):
        return f"{safe_name}{extension}"
    return safe_name


@_request_cache
def _owned_student_drive_folder_ids() -> set:
\
\
\
\

    links = _load_student_drive_links()
    pastas = set()
    for aluno in _students():
        aluno_id = str(aluno.get("id", "")).strip()
        folder_id = str(_first(aluno, "drive_folder_id", default="")).strip() or links.get(aluno_id, "")
        if folder_id:
            pastas.add(str(folder_id))
    return pastas


def _cached_drive_file_folder(file_id: str) -> str:

    cache = _load_student_drive_files_cache()
    for folder_id, files in (cache.get("folders", {}) or {}).items():
        if not isinstance(files, list):
            continue
        for item in files:
            if isinstance(item, dict) and str(item.get("id", "")) == str(file_id):
                return str(folder_id)
    return ""


def _drive_file_in_owned_student_folder(file_id: str, service: Any = None) -> bool:
\
\
\
\
\
\

    pastas = _owned_student_drive_folder_ids()
    if not pastas:
        return False
    if service is not None:
        try:
            metadata = service.files().get(
                fileId=file_id, fields="id, parents", supportsAllDrives=True
            ).execute()
            return any(str(parent) in pastas for parent in (metadata.get("parents") or []))
        except Exception as exc:
            app.logger.warning("Nao foi possivel conferir a pasta do arquivo %s no Drive: %s", file_id, exc)
            return False
    return _cached_drive_file_folder(file_id) in pastas


_DRIVE_FILE_NOT_OWNED_MSG = (
    "Nao foi possivel confirmar que este arquivo e de um aluno seu. "
    "Abra a pasta do aluno para atualizar a lista e tente de novo."
)


def _send_drive_file_download(file_id: str, fallback_url: str):
    cached_file = _find_cached_drive_file(file_id)
    drive = _drive_read_service_from_current_user()
    if not drive["service"]:
        if cached_file and _drive_file_in_owned_student_folder(file_id):
            return redirect(_drive_public_download_url(cached_file))
        if cached_file:
            flash(_DRIVE_FILE_NOT_OWNED_MSG, "error")
            return redirect(fallback_url)
        flash(drive["error"] or "Google Drive ainda nao esta conectado.", "error")
        return redirect(fallback_url)

    if not _drive_file_in_owned_student_folder(file_id, drive["service"]):
        flash(_DRIVE_FILE_NOT_OWNED_MSG, "error")
        return redirect(fallback_url)

    try:
        metadata = drive["service"].files().get(
            fileId=file_id,
            fields="id, name, mimeType, webViewLink",
            supportsAllDrives=True,
        ).execute()
        mime_type = metadata.get("mimeType") or "application/octet-stream"
        if mime_type == GOOGLE_DRIVE_FOLDER_MIME:
            return redirect(metadata.get("webViewLink") or f"https://drive.google.com/drive/folders/{file_id}")

        export_config = GOOGLE_DRIVE_EXPORTS.get(mime_type)
        if export_config:
            export_mime, extension = export_config
            media_request = drive["service"].files().export_media(fileId=file_id, mimeType=export_mime)
            download_mime = export_mime
            download_name = _drive_download_name(metadata.get("name") or "arquivo", extension)
        else:
            media_request = drive["service"].files().get_media(fileId=file_id)
            download_mime = mime_type
            download_name = metadata.get("name") or "arquivo"

        buffer = BytesIO()
        downloader = MediaIoBaseDownload(buffer, media_request)
        done = False
        while not done:
            _, done = downloader.next_chunk()
        buffer.seek(0)
        return send_file(
            buffer,
            mimetype=download_mime,
            as_attachment=True,
            download_name=download_name,
        )
    except HttpError as exc:
        if cached_file:
            return redirect(_drive_public_download_url(cached_file))
        flash(f"Falha ao baixar arquivo do Google Drive: {exc}", "error")
    except Exception as exc:
        app.logger.exception("Erro ao baixar arquivo do Google Drive")
        if cached_file:
            return redirect(_drive_public_download_url(cached_file))
        flash(f"Nao foi possivel baixar o arquivo: {exc}", "error")
    return redirect(fallback_url)


def _trash_drive_file(file_id: str) -> Dict[str, Any]:
    drive = _drive_service_from_current_user()
    if not drive["service"]:
        return {
            "ok": False,
            "error": drive["error"] or "Conecte sua conta Google para excluir arquivos do Drive.",
        }

    if not _drive_file_in_owned_student_folder(file_id, drive["service"]):
        return {"ok": False, "error": _DRIVE_FILE_NOT_OWNED_MSG}

    try:
        metadata = drive["service"].files().get(
            fileId=file_id,
            fields="id, name, mimeType, trashed",
            supportsAllDrives=True,
        ).execute()
        if metadata.get("mimeType") == GOOGLE_DRIVE_FOLDER_MIME:
            return {
                "ok": False,
                "error": "Por seguranca, exclua pastas diretamente no Google Drive. Pelo site, exclua apenas arquivos.",
            }
        if metadata.get("trashed"):
            _remove_cached_drive_file(file_id)
            return {"ok": True, "message": "Arquivo ja estava na lixeira do Drive e saiu da lista do site."}
        drive["service"].files().update(
            fileId=file_id,
            body={"trashed": True},
            fields="id, trashed",
            supportsAllDrives=True,
        ).execute()
        _remove_cached_drive_file(file_id)
        return {"ok": True, "message": "Arquivo movido para a lixeira do Google Drive."}
    except HttpError as exc:
        status = getattr(getattr(exc, "resp", None), "status", None)
        if status in (404, 410):
            removed = _remove_cached_drive_file(file_id)
            if removed:
                return {"ok": True, "message": "Arquivo nao existe mais no Drive e foi removido da lista do site."}
        if status == 403:
            return {
                "ok": False,
                "error": "O Google recusou a exclusao. Desconecte e conecte novamente sua conta Google para liberar a permissao completa do Drive.",
            }
        return {"ok": False, "error": f"Falha ao excluir arquivo do Google Drive: {exc}"}
    except Exception as exc:
        app.logger.exception("Erro ao excluir arquivo do Google Drive")
        return {"ok": False, "error": f"Nao foi possivel excluir o arquivo: {exc}"}


def _google_drive_context(aluno: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
\
\
\
\
\
\
\
\
\

    aluno_id = _first(aluno or {}, "id", default="")
    next_url = url_for("anamnese", aluno_id=aluno_id) + "#arquivos-aluno"
    force_refresh = request.args.get("atualizar_drive") == "1"

    context: Dict[str, Any] = {
        "enabled": _google_drive_enabled() or bool(GOOGLE_API_KEY),
        "can_connect": _google_drive_enabled(),
        "connected": False,
        "has_drive_scope": False,
        "ready": False,
        "can_upload": False,
        "read_only": True,
        "auth_mode": "",
        "error": "",
        "files": [],

        "refresh_url": url_for("anamnese", aluno_id=aluno_id, atualizar_drive=1) if aluno_id else "",
        "upload_url": url_for("upload_arquivo_anamnese", aluno_id=aluno_id) if aluno_id else "",
        "connect_url": url_for("google_calendar_connect", next=next_url),
        "link_folder_url": "",
        "unlink_folder_url": "",
        "linked_folder_id": "",
        "linked_folder_url": "",
    }


    oauth_drive = _drive_service_from_current_user()
    if oauth_drive["service"]:
        context.update({
            "enabled": True,
            "connected": True,
            "has_drive_scope": True,
            "ready": True,
            "can_upload": True,
            "read_only": False,
            "auth_mode": "oauth",
            "error": "",
        })
        if aluno:
            try:
                context["files"] = _drive_files_for_student(oauth_drive["service"], aluno)
            except HttpError as exc:
                context["error"] = f"Falha ao consultar arquivos no Google Drive: {exc}"
                context["ready"] = False
            except Exception as exc:
                app.logger.exception("Erro ao listar arquivos de anamnese no Drive")
                context["error"] = f"Nao foi possivel carregar arquivos: {exc}"
                context["ready"] = False
        return context


    api_drive = _drive_service_from_api_key()
    if api_drive["service"]:
        context.update({
            "enabled": True,
            "connected": False,
            "has_drive_scope": False,
            "ready": True,
            "can_upload": False,
            "read_only": True,
            "auth_mode": "api_key",
            "error": oauth_drive.get("error", ""),
        })
        if aluno:
            try:
                context["files"] = _drive_files_for_student(
                    api_drive["service"], aluno, prefer_direct=True
                )
            except Exception as exc:
                app.logger.warning("API Key Drive: erro ao listar arquivos: %s", exc)
        return context


    cached_files = _drive_cached_files_for_student(aluno) if aluno else []
    context["error"] = oauth_drive.get("error") or "Google Drive nao disponivel."
    if cached_files:
        context.update({
            "files": cached_files,
            "ready": True,
            "can_upload": False,
            "read_only": True,
            "auth_mode": "cache",
            "error": "",
        })
    return context


def _google_assessment_photos_context(aluno: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    aluno_id = _first(aluno or {}, "id", default="")
    next_url = url_for("avaliacoes", aluno_id=aluno_id) + "#fotos-avaliacao"
    context = {
        "enabled": _google_drive_enabled() or bool(GOOGLE_API_KEY),
        "can_connect": _google_drive_enabled(),
        "connected": False,
        "has_drive_scope": False,
        "ready": False,
        "can_upload": False,
        "read_only": True,
        "auth_mode": "",
        "error": "",
        "files": [],
        "connect_url": url_for("google_calendar_connect", next=next_url),
        "files_url": url_for("avaliacoes", aluno_id=aluno_id) + "#lista-fotos-avaliacao" if aluno_id else "",
        "refresh_url": url_for("avaliacoes", aluno_id=aluno_id, atualizar_drive=1) + "#lista-fotos-avaliacao" if aluno_id else "",
        "upload_url": url_for("upload_fotos_avaliacao", aluno_id=aluno_id) if aluno_id else "",
    }
    cached_files = _drive_cached_assessment_photos_for_student(aluno) if aluno else []
    if aluno and cached_files and request.args.get("atualizar_drive") != "1":
        context["files"] = cached_files
        context["ready"] = True
        context["can_upload"] = False
        context["read_only"] = True
        context["auth_mode"] = "cache"
        context["error"] = ""
        return context
    drive = _drive_read_service_from_current_user()
    context.update(
        {
            "enabled": drive["enabled"],
            "connected": drive["connected"],
            "has_drive_scope": drive["has_drive_scope"],
            "ready": bool(drive["service"]),
            "can_upload": bool(drive.get("can_upload")),
            "read_only": not bool(drive.get("can_upload")),
            "auth_mode": drive.get("auth_mode", ""),
            "error": drive["error"],
        }
    )
    cached_files = _drive_cached_assessment_photos_for_student(aluno) if aluno else []
    force_refresh = request.args.get("atualizar_drive") == "1"
    if aluno and cached_files and not force_refresh and not drive.get("can_upload"):
        context["files"] = cached_files
        context["ready"] = True
        context["can_upload"] = False
        context["read_only"] = True
        context["auth_mode"] = "cache"
        context["error"] = ""
        return context
    if aluno and drive["service"]:
        try:
            context["files"] = _drive_assessment_photos_for_student(
                drive["service"],
                aluno,
                create_missing=bool(drive.get("can_upload")),
            )
        except HttpError as exc:
            cached_files = _drive_cached_assessment_photos_for_student(aluno)
            if cached_files:
                context["files"] = cached_files
                context["ready"] = True
                context["can_upload"] = False
                context["read_only"] = True
                context["auth_mode"] = "cache"
                context["error"] = ""
            else:
                context["error"] = f"Falha ao consultar fotos no Google Drive: {exc}"
                context["ready"] = False
        except Exception as exc:
            app.logger.exception("Erro ao listar fotos de avaliacao no Google Drive")
            cached_files = _drive_cached_assessment_photos_for_student(aluno)
            if cached_files:
                context["files"] = cached_files
                context["ready"] = True
                context["can_upload"] = False
                context["read_only"] = True
                context["auth_mode"] = "cache"
                context["error"] = ""
            else:
                context["error"] = f"Nao foi possivel carregar as fotos da avaliacao: {exc}"
                context["ready"] = False
    elif aluno:
        cached_files = _drive_cached_assessment_photos_for_student(aluno)
        if cached_files:
            context["files"] = cached_files
            context["ready"] = True
            context["can_upload"] = False
            context["read_only"] = True
            context["auth_mode"] = "cache"
            context["error"] = ""
    return context


def _is_student_path(path: str) -> bool:
    legacy_student_paths = {
        "/agenda-aluno",
        "/agenda-aluno.html",
        "/aluno_dashboard.html",
        "/aluno_meu_treino.html",
        "/aluno_mensagens.html",
        "/aluno_treino_execucao.html",
        "/evolucao-aluno",
        "/evolucao-aluno.html",
    }
    return path == "/aluno" or path.startswith("/aluno/") or path in legacy_student_paths


def _dev_personal_user_from_env() -> Optional[Dict[str, Any]]:
    if not DEV_TEST_PERSONAL_ID:
        return None
    result = _select_one(TABLE_USUARIOS, DEV_TEST_PERSONAL_ID)
    row = result["data"] if result["ok"] else None
    if not row:
        app.logger.error(
            "DEV_TEST_PERSONAL_ID=%s nao existe em %s. O bypass usara a identidade ficticia, mas gravacoes sensiveis serao bloqueadas.",
            DEV_TEST_PERSONAL_ID,
            TABLE_USUARIOS,
        )
        return None
    role = _normalize_user_text(_first(row, "tipo_conta", default=""))
    if role not in {"personal trainer", "admin", "professor"}:
        app.logger.error(
            "DEV_TEST_PERSONAL_ID=%s existe, mas tipo_conta=%s nao pode atuar como personal de teste.",
            DEV_TEST_PERSONAL_ID,
            _first(row, "tipo_conta", default=""),
        )
        return None
    return _session_payload_from_user_row(row, {"sub": "dev-auth-personal"})


def _dev_student_user_from_env() -> Optional[Dict[str, Any]]:
    if not DEV_TEST_ALUNO_ID:
        return None
    result = _select_one(TABLE_ALUNOS, DEV_TEST_ALUNO_ID)
    row = result["data"] if result["ok"] else None
    if not row:
        app.logger.error(
            "DEV_TEST_ALUNO_ID=%s nao existe em %s. O bypass usara a identidade ficticia de aluno.",
            DEV_TEST_ALUNO_ID,
            TABLE_ALUNOS,
        )
        return None
    return _session_payload_from_student_row(row, {"sub": "dev-auth-aluno"})


def _dev_user_for_path(path: str) -> Dict[str, Any]:
    if _is_student_path(path):
        configured_student = _dev_student_user_from_env()
        if configured_student:
            return configured_student
        return {
            "id": DEV_ALUNO_ID,
            "email": "aluno.teste@confie.local",
            "nome": "Aluno Teste",
            "tipo_conta": "Aluno",
            "auth_user_id": "dev-auth-aluno",
        }
    configured_personal = _dev_personal_user_from_env()
    if configured_personal:
        return configured_personal
    return {
        "id": DEV_PERSONAL_ID,
        "email": "personal.teste@confie.local",
        "nome": "Personal Teste",
        "tipo_conta": "Personal Trainer",
        "auth_user_id": "dev-auth-personal",
    }


def _dev_personal_write_error() -> str:
    if not DEV_BYPASS_AUTH:
        return ""
    personal_id = _current_personal_id()
    if not DEV_TEST_PERSONAL_ID:
        return "Configure DEV_TEST_PERSONAL_ID com o UUID de um personal real em tb_usuario para testar agendamentos."
    if personal_id != DEV_TEST_PERSONAL_ID:
        return "DEV_TEST_PERSONAL_ID nao foi aplicado a sessao de teste. Recarregue a pagina e verifique os logs."
    result = _select_one(TABLE_USUARIOS, personal_id)
    row = result["data"] if result["ok"] else None
    if not row:
        return f"DEV_TEST_PERSONAL_ID={personal_id} nao existe em {TABLE_USUARIOS}; agendamento de teste nao foi salvo."
    role = _normalize_user_text(_first(row, "tipo_conta", default=""))
    if role not in {"personal trainer", "admin", "professor"}:
        return f"DEV_TEST_PERSONAL_ID={personal_id} existe, mas nao e um personal/admin/professor valido para agendamentos."
    return ""


def _ensure_dev_session() -> None:
    if not DEV_BYPASS_AUTH or request.endpoint == "static":
        return
    current = _session_user()
    expected = _dev_user_for_path(request.path)
    if current["email"] != expected["email"] or current["tipo_conta"] != expected["tipo_conta"]:
        _set_session_user(expected)


@app.before_request
def _apply_dev_auth_bypass():
    _ensure_dev_session()


_CSP_POLICY = (
    "default-src 'self'; "
    "base-uri 'self'; "
    "object-src 'none'; "
    "frame-ancestors 'self'; "
    "form-action 'self'; "
    "img-src 'self' data: https:; "
    "font-src 'self' data:; "
    "style-src 'self' 'unsafe-inline'; "
    "script-src 'self' 'unsafe-inline'; "
    "connect-src 'self'; "
    "frame-src https://drive.google.com https://docs.google.com https://www.youtube.com https://player.vimeo.com"
)


_CSP_POLICY_FB_CONNECT = (
    "default-src 'self'; "
    "base-uri 'self'; "
    "object-src 'none'; "
    "frame-ancestors 'self'; "
    "form-action 'self'; "
    "img-src 'self' data: https:; "
    "font-src 'self' data:; "
    "style-src 'self' 'unsafe-inline'; "
    "script-src 'self' 'unsafe-inline' https://connect.facebook.net; "
    "connect-src 'self' https://graph.facebook.com https://www.facebook.com; "
    "frame-src https://drive.google.com https://docs.google.com https://www.youtube.com https://player.vimeo.com "
    "https://www.facebook.com https://web.facebook.com https://connect.facebook.net https://staticxx.facebook.com"
)


@app.after_request
def _add_security_headers(response):
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("X-XSS-Protection", "1; mode=block")
    if request.endpoint == "conectar_whatsapp":
        response.headers["Content-Security-Policy"] = _CSP_POLICY_FB_CONNECT
    else:
        response.headers.setdefault("Content-Security-Policy", _CSP_POLICY)

    if _PROD_HTTPS:
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    return response


_STATIC_VERSIONED_MAX_AGE = 365 * 24 * 3600
app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 3600
_static_version_cache: Dict[str, str] = {}


def _static_file_version(filename: str) -> str:
    version = _static_version_cache.get(filename)
    if version is None:
        try:
            version = str(int((STATIC_DIR / filename).stat().st_mtime))
        except (OSError, ValueError):
            version = ""
        _static_version_cache[filename] = version
    return version


@app.url_defaults
def _version_static_urls(endpoint: str, values: Dict[str, Any]) -> None:
    if endpoint != "static" or "v" in values:
        return
    filename = values.get("filename")
    if filename:
        version = _static_file_version(str(filename))
        if version:
            values["v"] = version


_GZIP_MIMETYPES = {
    "text/html",
    "text/css",
    "text/plain",
    "text/javascript",
    "application/javascript",
    "application/json",
    "image/svg+xml",
}
_GZIP_MIN_BYTES = 1024
_gzip_static_cache: Dict[tuple, bytes] = {}


@app.after_request
def _cache_and_compress(response):
    if request.endpoint == "static" and response.status_code in (200, 304) and request.args.get("v"):
        response.headers["Cache-Control"] = f"public, max-age={_STATIC_VERSIONED_MAX_AGE}, immutable"

    if (
        response.status_code != 200
        or "Content-Encoding" in response.headers
        or response.mimetype not in _GZIP_MIMETYPES
        or "gzip" not in (request.headers.get("Accept-Encoding") or "").lower()
    ):
        return response


    if request.endpoint == "static" and response.direct_passthrough:
        response.direct_passthrough = False
    elif response.direct_passthrough or response.is_streamed:
        return response

    etag, _weak = response.get_etag()
    cache_key = (request.path, etag) if request.endpoint == "static" and etag else None
    compressed = _gzip_static_cache.get(cache_key) if cache_key else None
    if compressed is None:
        data = response.get_data()
        if len(data) < _GZIP_MIN_BYTES:
            return response
        compressed = gzip.compress(data, compresslevel=6)
        if cache_key:
            _gzip_static_cache[cache_key] = compressed
    response.set_data(compressed)
    response.headers["Content-Encoding"] = "gzip"
    response.vary.add("Accept-Encoding")


    if etag:
        response.set_etag(etag, weak=True)
    return response


@app.errorhandler(413)
def _handle_upload_too_large(error):
    limit_mb = app.config.get("MAX_CONTENT_LENGTH", 64 * 1024 * 1024) // (1024 * 1024)
    flash(f"Arquivo muito grande. O tamanho maximo permitido e {limit_mb} MB.", "error")
    return redirect(request.referrer or url_for("dashboard")), 413


@app.errorhandler(429)
def _handle_rate_limit(error):
    flash("Muitas tentativas de login em sequencia. Aguarde alguns minutos e tente novamente.", "error")
    try:
        return render_template("Login.html", **_common_brand_context()), 429
    except Exception:
        return "Muitas tentativas. Tente novamente em alguns minutos.", 429


def _normalize_user_text(value: Any) -> str:
    text = unicodedata.normalize("NFKD", str(value or ""))
    return "".join(ch for ch in text if not unicodedata.combining(ch)).strip().lower()


def _is_platform_owner(user: Optional[Dict[str, Any]] = None) -> bool:
\
\
\
\

    if DEV_BYPASS_AUTH:
        return True

    current = user or _session_user()
    role = _normalize_user_text(current.get("tipo_conta"))
    if role not in {"personal trainer", "admin", "professor"}:
        return False

    user_id = str(current.get("id") or "").strip()
    email = str(current.get("email") or "").strip().lower()

    if user_id and user_id in PLATFORM_OWNER_IDS:
        return True
    return bool(email and email in PLATFORM_OWNER_EMAILS)


def _is_admin_user(user: Optional[Dict[str, Any]] = None) -> bool:

    if DEV_BYPASS_AUTH:
        return True
    current = user or _session_user()
    if _normalize_user_text(current.get("tipo_conta")) == "admin":
        return True

    return _is_platform_owner(current)


def _current_personal_id() -> str:
    current = _session_user()
    role = _normalize_user_text(current.get("tipo_conta"))
    if role not in {"personal trainer", "admin", "professor"}:
        return ""
    return str(current.get("id") or "").strip()


def _student_owner_value(row: Dict[str, Any]) -> str:
    return str(_first(row, STUDENT_OWNER_FIELD, "profissional_id", "personal_id", "usuario_id", default="")).strip()


def _row_owner_value(row: Dict[str, Any]) -> str:
    return str(_first(row, "profissional_id", "personal_id", "usuario_id", default="")).strip()


def _owner_visible_to_current_personal(row: Dict[str, Any]) -> bool:
    personal_id = _current_personal_id()
    if not personal_id:
        return True


    if _is_platform_owner():
        return True
    owner_id = _row_owner_value(row)
    if owner_id:
        return owner_id == personal_id


    return False


def _student_visible_to_current_personal(row: Dict[str, Any]) -> bool:
    personal_id = _current_personal_id()
    if not personal_id:
        return True
    if _is_platform_owner():
        return True
    owner_id = _student_owner_value(row)
    if owner_id:
        return owner_id == personal_id

    return False


def _owned_student_or_none(aluno_id: str) -> Optional[Dict[str, Any]]:
    aluno_id = str(aluno_id or "").strip()
    if not aluno_id:
        return None
    return next((aluno for aluno in _students() if str(aluno.get("id", "")) == aluno_id), None)


def _record_for_owned_student_or_none(table: str, row_id: str) -> Optional[Dict[str, Any]]:
    result = _select_one(table, row_id)
    row = result["data"] if result["ok"] else None
    if not row:
        return None
    aluno_id = str(_first(row, "aluno_id", default=""))
    return row if aluno_id and _owned_student_or_none(aluno_id) else None


def _exercise_deletable_by_current_user(exercicio: Dict[str, Any]) -> bool:
\
\
\
\
\
\
\
\
\
\


    if not has_request_context():
        return False
    if _is_platform_owner():
        return True
    personal_id = _current_personal_id()
    if not personal_id:
        return False
    return str(_first(exercicio, "criado_por", default="")).strip() == personal_id


def _is_public_or_student_path(path: str) -> bool:
    if path.startswith("/static/"):
        return True
    public_paths = {
        "/",
        "/index.html",
        "/login",
        "/login.html",
        "/Login.html",
        "/logout",
        "/cadastro",
        "/Cadastro.html",
        "/login/google",
        "/cadastro/google",
        "/cadastro/google/completar",
        "/google-calendar/callback",
    }
    return path in public_paths or _is_student_path(path)


@app.before_request
def _restrict_admin_api_for_students():
    if DEV_BYPASS_AUTH or request.endpoint == "static":
        return None
    if _is_public_or_student_path(request.path):
        return None

    current = _session_user()
    current_role = _normalize_user_text(current.get("tipo_conta"))
    if not current.get("email"):
        return None
    if request.path.startswith("/api/") and current_role == "aluno":
        return {"ok": False, "data": None, "error": "Voce nao tem permissao para acessar esta area."}, 403
    return None


def _find_user_by_email(email: str) -> Dict[str, Any]:
    return _select_first_by(TABLE_USUARIOS, "email", email.strip().lower())


def _set_user_password_by_email(email: str, senha_hash: str) -> Dict[str, Any]:
\
\
\
\

    email = (email or "").strip().lower()

    def _op():
        return _admin_client().table(TABLE_USUARIOS).update({"senha_hash": senha_hash}).eq("email", email).execute()

    return _run_query(_op)


def _local_auth_schema_message() -> str:
    return (
        "A tabela tb_usuario precisa ter a coluna senha_hash do tipo text. "
        "No Supabase, rode: alter table public.tb_usuario add column if not exists senha_hash text;"
    )


def _auth_write_error_message(error: Optional[str]) -> str:
    if not error:
        return "Nao foi possivel criar a conta."
    lowered = error.lower()
    if "status_aprovacao" in lowered and ("schema cache" in lowered or "pgrst204" in lowered):
        return (
            "O fluxo de aprovacao de Personal Trainer ainda nao foi configurado no Supabase. "
            "Para cadastro de aluno, selecione o tipo de conta Aluno."
        )
    if "row-level security" in lowered or "42501" in lowered:
        return (
            "O Supabase bloqueou o cadastro por RLS. Preencha SUPABASE_SERVICE_KEY no .env "
            "com a service_role key do projeto ou crie uma policy de insert para tb_usuario."
        )
    if "invalid input syntax for type uuid" in lowered and "senha_hash" in lowered:
        return "A coluna senha_hash esta com tipo errado. Ela precisa ser text, nao uuid."
    return error


APPROVAL_STATUS_PENDING = "pendente"
APPROVAL_STATUS_APPROVED = "aprovado"
APPROVAL_STATUS_REJECTED = "reprovado"
APPROVAL_REQUIRED_ROLES = {"personal trainer", "professor"}


def _normalized_role(value: Any) -> str:
    return str(value or "").strip().lower()


def _requires_personal_approval(tipo_conta: Any) -> bool:
    return _normalized_role(tipo_conta) in APPROVAL_REQUIRED_ROLES


def _approval_status(row: Dict[str, Any]) -> str:
    return str(_first(row, "status_aprovacao", default=APPROVAL_STATUS_APPROVED)).strip().lower()


def _personal_access_message(row: Dict[str, Any]) -> str:
    status = _approval_status(row)
    if status == APPROVAL_STATUS_PENDING:
        return "Seu cadastro ainda esta em analise. Aguarde a aprovacao do administrador."
    if status == APPROVAL_STATUS_REJECTED:
        return "Seu cadastro nao foi aprovado. Entre em contato com o administrador da plataforma."
    return ""


def _can_access_personal_area(row: Dict[str, Any]) -> bool:
    if not _requires_personal_approval(_first(row, "tipo_conta", default="")):
        return True
    return _approval_status(row) == APPROVAL_STATUS_APPROVED


def _current_user_can_approve_personal() -> bool:
\
\
\
\

    return _is_admin_user()


def _apply_signup_approval_fields(payload: Dict[str, Any]) -> Dict[str, Any]:
    if _requires_personal_approval(payload.get("tipo_conta")):
        payload["status_aprovacao"] = APPROVAL_STATUS_PENDING
        payload["solicitacao_acesso_em"] = datetime.utcnow().isoformat()
    return payload


def _is_pending_personal_candidate(row: Dict[str, Any]) -> bool:
    return _requires_personal_approval(_first(row, "tipo_conta", default="")) and _approval_status(row) == APPROVAL_STATUS_PENDING


def _pending_personal_candidates() -> List[Dict[str, Any]]:
    rows = _load_rows(TABLE_USUARIOS, order="created_at", desc=True)
    candidates: List[Dict[str, Any]] = []
    for row in rows:
        if not _is_pending_personal_candidate(row):
            continue
        candidates.append(
            {
                **row,
                "id": _first(row, "id", default=""),
                "nome": _first(row, "nome", default="Sem nome"),
                "email": _first(row, "email", default="Email nao informado"),
                "tipo_conta": _first(row, "tipo_conta", default="Personal Trainer"),
                "solicitacao_label": _fmt_datetime(_first(row, "solicitacao_acesso_em", "created_at", default="")) or "Data nao informada",
            }
        )
    return candidates


def _current_user_row() -> Optional[Dict[str, Any]]:
    email = (session.get("user_email") or "").strip().lower()
    if not email:
        return _dev_user_for_path(request.path) if DEV_BYPASS_AUTH else None
    result = _find_user_by_email(email)
    if result["ok"] and result["data"]:
        return result["data"]
    return _dev_user_for_path(request.path) if DEV_BYPASS_AUTH else None


@_request_memo
def _current_student_row() -> Optional[Dict[str, Any]]:
    current = _session_user()
    if not current["email"]:
        if DEV_BYPASS_AUTH:
            return {
                "id": DEV_ALUNO_ID,
                "nome": "Aluno Teste",
                "email": "aluno.teste@confie.local",
                "telefone": "",
                "objetivo": "Testar as telas",
                "status": "ativo",
                "plano": "Teste",
            }
        return None
    current_email = str(current["email"] or "").strip().lower()
    current_user_id = str(current["id"] or "").strip()
    current_auth_user_id = str(current["auth_user_id"] or "").strip()


    by_email = _select_first_by(TABLE_ALUNOS, "email", current_email)
    candidatos: List[Dict[str, Any]] = []
    if by_email["ok"] and by_email["data"]:
        candidatos.append(by_email["data"])

    for row in _load_rows(TABLE_ALUNOS):
        row_email = str(_first(row, "email", default="")).strip().lower()
        row_id = str(_first(row, "id", default="")).strip()
        row_auth_user_id = str(_first(row, "auth_user_id", default="")).strip()
        casa = (
            (current_email and row_email == current_email)
            or (current_auth_user_id and row_auth_user_id == current_auth_user_id)
            or (current_user_id and row_id == current_user_id)
        )
        if casa and not any(str(item.get("id", "")) == row_id for item in candidatos):
            candidatos.append(row)

    if candidatos:


        if len(candidatos) > 1:
            ids = [str(item.get("id", "")) for item in candidatos]
            app.logger.warning(
                "Aluno %s tem %s cadastros (%s); usando o que tem treino.",
                current_email or current_user_id,
                len(candidatos),
                ", ".join(ids),
            )
            com_treino = [
                item
                for item in candidatos
                if _load_rows(TABLE_TREINOS, filters={"aluno_id": item.get("id")})
            ]
            if com_treino:
                return com_treino[0]
        return candidatos[0]

    if DEV_BYPASS_AUTH:
        return {
            "id": DEV_ALUNO_ID,
            "nome": current["nome"] or "Aluno Teste",
            "email": current["email"] or "aluno.teste@confie.local",
            "telefone": "",
            "objetivo": "Testar as telas",
            "status": "ativo",
            "plano": "Teste",
        }
    return None


@_request_cache
def _current_student_personal_id() -> str:
\
\
\
\
\
\
\
\
\

    aluno = _current_student_row() or {}
    owner = _student_owner_value(aluno)
    if owner:
        return owner


    outros_ids = _current_student_aluno_ids() - {str(aluno.get("id", "")).strip()}
    if not outros_ids:
        return ""
    for row in _load_rows(TABLE_ALUNOS):
        if str(_first(row, "id", default="")).strip() in outros_ids:
            owner = _student_owner_value(row)
            if owner:
                return owner
    return ""


@_request_cache
def _student_contact_personal_ids() -> List[str]:
\
\
\
\
\

    personal_id = _current_student_personal_id()
    if personal_id:
        return [personal_id]


    ids: List[str] = []
    aluno_id = str(_first(_current_student_row() or {}, "id", default="")).strip()
    if not aluno_id:
        return ids
    for row in _optional_rows(TABLE_MENSAGENS, order="created_at"):
        if not _message_involves_student(row, aluno_id):
            continue
        anterior = str(_first(row, "profissional_id", default="")).strip()
        if anterior and anterior not in ids:
            ids.append(anterior)
    return ids


def _belongs_to_student_personal(row: Dict[str, Any], personal_id: str) -> bool:
\
\
\
\

    owner_id = _row_owner_value(row)
    if personal_id:
        return owner_id == personal_id
    return not owner_id


@app.before_request
def _barrar_aluno_bloqueado():
\
\
\
\
\
\

    if DEV_BYPASS_AUTH:
        return None

    if (request.endpoint or "") in {"static", "login", "logout"}:
        return None
    if (session.get("user_role") or "").strip().lower() != "aluno":
        return None
    email = (session.get("user_email") or "").strip().lower()
    if not email:
        return None
    aluno_row = _aluno_row_by_email(email)
    if aluno_row and _as_bool(_first(aluno_row, "acesso_bloqueado", default=False)):
        session.clear()
        flash("Seu acesso esta suspenso no momento. Fale com seu personal para liberar novamente.", "error")
        return redirect(url_for("login"))
    return None


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if DEV_BYPASS_AUTH:
            _ensure_dev_session()
        if not session.get("user_email"):
            flash("Entre na plataforma para continuar.", "error")
            next_url = request.full_path if request.query_string else request.path
            return redirect(url_for("login", next=next_url))
        return view(*args, **kwargs)

    return wrapped


def role_required(*allowed_roles: str):
    def decorator(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if DEV_BYPASS_AUTH:
                _ensure_dev_session()
            current_role = (session.get("user_role") or "").strip().lower()
            if current_role not in [role.lower() for role in allowed_roles]:
                flash("Voce nao tem permissao para acessar esta area.", "error")
                return redirect(url_for("dashboard" if current_role != "aluno" else "aluno_dashboard"))
            return view(*args, **kwargs)

        return wrapped

    return decorator


def _common_brand_context() -> Dict[str, Any]:
    return {
        "marca_nome": BRAND_NAME,
        "marca_logo_url_valor": BRAND_LOGO_URL,
        "brand_name": BRAND_NAME,
        "brand_logo_url": BRAND_LOGO_URL,
        "home_url": "/index.html",
        "recuperar_senha_url": url_for("recuperar_senha"),
        "google_login_enabled": _google_calendar_enabled(),
        "google_login_url": url_for("google_login") if _google_calendar_enabled() else "",
        "google_signup_enabled": _google_calendar_enabled(),
        "google_signup_url": url_for("google_signup") if _google_calendar_enabled() else "",
    }


def _absolute_url(endpoint: str, **values: Any) -> str:
    if PUBLIC_BASE_URL:
        return f"{PUBLIC_BASE_URL}{url_for(endpoint, **values)}"
    if not has_request_context():
        with app.test_request_context(base_url=f"http://127.0.0.1:{DEFAULT_PORT}"):
            return url_for(endpoint, _external=True, **values)
    return url_for(endpoint, _external=True, **values)


def _deliver_email(to: Any, subject: str, title: str, body: str, action_text: str = "", action_url: str = "") -> Dict[str, Any]:
\
\
\
\
\
\
\
\

    html = render_email_html(title, body, action_text, action_url)
    text = "\n\n".join(part for part in [title, body.strip(), action_url] if part)
    try:
        resultado = send_email(to, subject, html, text=text)
    except EmailDeliveryError as exc:
        app.logger.warning("Falha ao enviar email via Resend: %s", exc)
        resultado = {"ok": False, "error": str(exc)}
    if resultado.get("ok"):
        return resultado

    destinatarios = [to] if isinstance(to, str) else list(to or [])
    enviados = []
    for destino in destinatarios:
        destino = str(destino or "").strip()
        if destino:
            enviados.append(_send_email(destino, subject, text, html))
    if enviados and all(item.get("ok") for item in enviados):
        return {"ok": True, "via": "smtp"}

    erro = next((item.get("error") for item in enviados if not item.get("ok")), None)
    erro = erro or resultado.get("error") or resultado
    app.logger.warning("Email nao enviado: %s", erro)
    return {"ok": False, "error": str(erro)}


def _send_welcome_email(user: Dict[str, Any]) -> Dict[str, Any]:
    nome = str(_first(user, "nome", default="")).strip() or "tudo bem"
    return _deliver_email(
        _first(user, "email", default=""),
        "Cadastro confirmado no CONFIE Personal",
        "Cadastro confirmado",
        f"Olá, {nome}!\n\nSeu cadastro no CONFIE Personal foi concluído com sucesso. Agora você já pode acessar a plataforma.",
        "Entrar na plataforma",
        _absolute_url("login"),
    )


def _send_password_reset_email(user: Dict[str, Any], token: str) -> Dict[str, Any]:
    reset_url = _absolute_url("redefinir_senha", token=token)
    nome = str(_first(user, "nome", default="")).strip() or "tudo bem"
    return _deliver_email(
        _first(user, "email", default=""),
        "Recuperação de senha",
        "Recuperação de senha",
        f"Olá, {nome}!\n\nRecebemos uma solicitação para redefinir sua senha. Use o link abaixo em até 1 hora. Se você não solicitou, ignore este e-mail.",
        "Redefinir senha",
        reset_url,
    )


def _send_schedule_reminder_email(aluno: Dict[str, Any], compromisso: Dict[str, Any]) -> Dict[str, Any]:
    nome = str(_first(aluno, "nome", default="")).strip() or "aluno"
    data = _fmt_date(_first(compromisso, "data", default=""))
    hora = _first(compromisso, "hora", "inicio_hora", default="")
    titulo = _first(compromisso, "titulo", default="Aula")
    return _deliver_email(
        _first(aluno, "email", default=""),
        "Lembrete de aula agendada",
        "Lembrete de aula agendada",
        f"Olá, {nome}!\n\nVocê tem {titulo} agendada para {data} às {hora}.",
        "Ver agenda",
        _absolute_url("agenda_aluno"),
    )


def _send_student_booked_class_email(personal: Dict[str, Any], aluno: Dict[str, Any], compromisso: Dict[str, Any]) -> Dict[str, Any]:
    personal_nome = str(_first(personal, "nome", default="")).strip() or "tudo bem"
    aluno_nome = str(_first(aluno, "nome", default="")).strip() or "Aluno"
    data = _fmt_date(_first(compromisso, "data", default=""))
    hora = _first(compromisso, "hora", "inicio_hora", default="")
    titulo = _first(compromisso, "titulo", default="Aula")
    return _deliver_email(
        _first(personal, "email", default=""),
        "Aula marcada por aluno",
        "Aula marcada por aluno",
        f"Olá, {personal_nome}!\n\n{aluno_nome} marcou {titulo} para {data} às {hora}.",
        "Ver agenda",
        _absolute_url("agenda"),
    )


def _send_overdue_payment_email(aluno: Dict[str, Any], pagamento: Dict[str, Any]) -> Dict[str, Any]:
    nome = str(_first(aluno, "nome", default="")).strip() or "aluno"
    vencimento = _fmt_date(_first(pagamento, "data_vencimento", "data_parcela", "atualizado_em", "created_at", default=""))
    valor = _first(pagamento, "valor", "preco", "valor_pago", default="")
    valor_texto = f" no valor de {_currency(valor)}" if valor not in (None, "") else ""
    return _deliver_email(
        _first(aluno, "email", default=_first(pagamento, "email", default="")),
        "Pagamento em atraso",
        "Pagamento em atraso",
        f"Olá, {nome}!\n\nIdentificamos uma parcela pendente{valor_texto} com vencimento em {vencimento or 'data anterior'}. Regularize quando puder ou fale com seu personal se precisar de ajuda.",
        "Ver financeiro",
        _absolute_url("aluno_financeiro"),
    )


def _send_new_message_email(recipient: Dict[str, Any], sender_name: str) -> Dict[str, Any]:
    nome = str(_first(recipient, "nome", default="")).strip() or "tudo bem"
    role = str(_first(recipient, "tipo_conta", default="")).strip().lower()
    endpoint = "aluno_mensagens" if role == "aluno" else "mensagens"
    title = "Nova mensagem aguardando leitura"
    body = f"Olá, {nome}!\n\nVocê recebeu uma nova mensagem de {sender_name} dentro do CONFIE Personal."
    action_url = _absolute_url(endpoint)
    html = render_email_html(title, body, "Abrir mensagens", action_url)
    text = "\n\n".join(part for part in [title, body.strip(), action_url] if part)
    return _send_email(_first(recipient, "email", default=""), "Nova mensagem na plataforma", text, html)


def _user_by_id(user_id: Any) -> Dict[str, Any]:
    if not user_id:
        return {}
    result = _select_one(TABLE_USUARIOS, str(user_id))
    return result["data"] if result["ok"] and result["data"] else {}


def _login_context(next_url: str = "") -> Dict[str, Any]:
    context = _common_brand_context()
    safe_next = _safe_next_url(next_url, "")
    context["next_url"] = safe_next
    if _google_calendar_enabled():
        context["google_login_url"] = url_for("google_login", next=safe_next) if safe_next else url_for("google_login")
        context["google_signup_url"] = url_for("google_signup", next=safe_next) if safe_next else url_for("google_signup")
    return context


def _personal_context(pagina_ativa: str) -> Dict[str, Any]:
    user = _session_user()
    return {
        **_common_brand_context(),
        "pagina_ativa": pagina_ativa,
        "profissional_id": user["id"],
        "profissional_nome": user["nome"] or "Personal Trainer",
        "nome_usuario": user["nome"] or "Personal Trainer",
        "dashboard_url": url_for("dashboard"),
        "alunos_url": url_for("alunos"),
        "treinos_url": url_for("treinos"),
        "agenda_url": url_for("agenda"),
        "mensagens_url": url_for("mensagens"),
        "anamnese_url": url_for("anamnese"),
        "observacoes_url": url_for("observacoes"),
        "avaliacoes_url": url_for("avaliacoes"),
        "evolucao_url": url_for("evolucao"),
        "financeiro_url": url_for("financeiro"),
        "lembretes_url": url_for("lembretes_whatsapp_manual"),
        "exercicios_url": url_for("exercicios"),
        "relatorio_url": url_for("relatorio"),
        "configuracoes_url": url_for("configuracoes"),
        "logout_url": url_for("logout"),


        "home_url": url_for("logout"),
        "whatsapp_configurado": wa.whatsapp_configurado(),
        "whatsapp_lembretes_aulas_url": url_for("whatsapp_lembretes_aulas"),
        "whatsapp_lembretes_mensalidades_url": url_for("whatsapp_lembretes_mensalidades"),
    }


def _student_context(pagina_ativa: str) -> Dict[str, Any]:
    user = _session_user()
    aluno = _current_student_row() or {}
    aluno_nome = _first(aluno, "nome", default=user["nome"] or "Aluno")
    aluno_id = _first(aluno, "id", default=user["id"])
    _wa_saudacao = f"Ola! Sou {aluno_nome}, aluno(a) do {BRAND_NAME}."
    return {
        **_common_brand_context(),
        "pagina_ativa": pagina_ativa,
        "aluno_nome": aluno_nome,
        "aluno_id": aluno_id,
        "personal_whatsapp_numero": wa.personal_whatsapp(),
        "personal_whatsapp_url": wa.link_click_to_chat(wa.personal_whatsapp(), _wa_saudacao),
        "dashboard_url": url_for("aluno_dashboard"),
        "aluno_dashboard_url": url_for("aluno_dashboard"),
        "meu_treino_url": url_for("aluno_meu_treino"),
        "aluno_treinos_url": url_for("aluno_meu_treino"),
        "agenda_aluno_url": url_for("agenda_aluno"),
        "aluno_agenda_url": url_for("agenda_aluno"),
        "mensagens_url": url_for("aluno_mensagens"),
        "aluno_mensagens_url": url_for("aluno_mensagens"),
        "aluno_financeiro_url": url_for("aluno_financeiro"),
        "aluno_checkins_url": url_for("aluno_checkins"),
        "evolucao_url": url_for("evolucao_aluno"),
        "evolucao_aluno_url": url_for("evolucao_aluno"),
        "logout_url": url_for("logout"),


        "home_url": url_for("logout"),
    }


def _load_rows(table: str, *, filters: Optional[Dict[str, Any]] = None, order: Optional[str] = None, desc: bool = False) -> List[Dict[str, Any]]:
\
\
\
\
\
\
\
\

    result = _select_all(table, filters=filters, order=order, desc=desc)
    if not result["ok"]:
        return []
    return result["data"]


@_request_cache
def _students() -> List[Dict[str, Any]]:
    rows = _load_rows(TABLE_ALUNOS)
    planos_por_id = {str(row.get("id")): row for row in _optional_rows(TABLE_PLANOS)}
    normalized: List[Dict[str, Any]] = []
    for row in rows:
        if not _student_visible_to_current_personal(row):
            continue
        name = _first(row, "nome", "name", default="Aluno")
        plano_id = _first(row, "plano", default="")
        plano_ref = planos_por_id.get(str(plano_id), {})
        normalized.append(
            {
                **row,
                "id": row.get("id", ""),
                "nome": name,
                "email": _first(row, "email", default=""),
                "telefone": _first(row, "telefone", "celular", "phone", default=""),
                "data_nascimento": _fmt_date(_first(row, "data_nascimento", "nascimento")),
                "data_nascimento_iso": _data_iso(_first(row, "data_nascimento", "nascimento")),
                "sexo": _sexo_normalizado(_first(row, "sexo")),
                "objetivo": _first(row, "objetivo", "goal", default="Nao informado"),
                "status": _human_status(_first(row, "status", default="ativo")),
                "plano_id": plano_id,
                "plano": _first(row, "plano_descricao", default=_first(plano_ref, "nome", default=plano_id or "Nao definido")),
                "profissional_id": _student_owner_value(row),
                "avatar_iniciais": _initials(name),
                "acesso_bloqueado": _as_bool(_first(row, "acesso_bloqueado", default=False)),
            }
        )
    normalized.sort(key=lambda aluno: _normalize_user_text(aluno.get("nome") or ""))
    return normalized


def _aluno_row_by_email(email: str) -> Optional[Dict[str, Any]]:
\
\
\
\
\
\

    email = str(email or "").strip().lower()
    if not email:
        return None
    result = _select_first_by(TABLE_ALUNOS, "email", email)
    if result["ok"] and result["data"]:
        return result["data"]
    for row in _load_rows(TABLE_ALUNOS):
        if str(_first(row, "email", default="")).strip().lower() == email:
            return row
    return None


def _students_for_background_jobs() -> List[Dict[str, Any]]:
    rows = _load_rows(TABLE_ALUNOS)
    planos_por_id = {str(row.get("id")): row for row in _optional_rows(TABLE_PLANOS)}
    normalized: List[Dict[str, Any]] = []
    for row in rows:
        name = _first(row, "nome", "name", default="Aluno")
        plano_id = _first(row, "plano", default="")
        plano_ref = planos_por_id.get(str(plano_id), {})
        normalized.append(
            {
                **row,
                "id": row.get("id", ""),
                "nome": name,
                "email": _first(row, "email", default=""),
                "plano_id": plano_id,
                "plano": _first(row, "plano_descricao", default=_first(plano_ref, "nome", default=plano_id or "Nao definido")),
                "profissional_id": _student_owner_value(row),
            }
        )
    return normalized


def _parse_dias_semana_tag(raw: str) -> List[str]:
    valores = [item.strip() for item in (raw or "").split(",") if item.strip()]
    return [dia for dia in DIAS_SEMANA if dia in valores]


def _split_exercise_line(text: Any) -> Dict[str, Any]:
    line = str(text or "").strip()
    if not line:
        return {"nome": "", "prescricao": "", "carga": "", "descanso": "", "dias_semana": []}

    carga = ""
    descanso = ""
    dias_semana: List[str] = []
    if "::" in line:
        segments = line.split("::")
        line = segments[0].strip()
        carga = segments[1].strip() if len(segments) > 1 else ""
        descanso = segments[2].strip() if len(segments) > 2 else ""
        dias_semana = _parse_dias_semana_tag(segments[3]) if len(segments) > 3 else []

    name, separator, prescription = line.partition(" - ")
    if not separator:
        name, separator, prescription = line.partition("-")
    if separator:
        return {
            "nome": name.strip() or line,
            "prescricao": prescription.strip(),
            "carga": carga,
            "descanso": descanso,
            "dias_semana": dias_semana,
        }
    tail_match = re.match(
        r"^(?P<nome>.+?)\s+(?P<prescricao>(?:\d+\s*(?:x|de)\s*\d+|\d+\s*(?:reps?|repeticoes|repetições)|\d+\s*(?:s|seg|segundos)\b).*)$",
        line,
        flags=re.IGNORECASE,
    )
    if tail_match:
        return {
            "nome": tail_match.group("nome").strip(),
            "prescricao": tail_match.group("prescricao").strip(),
            "carga": carga,
            "descanso": descanso,
            "dias_semana": dias_semana,
        }
    return {
        "nome": line,
        "prescricao": "",
        "carga": carga,
        "descanso": descanso,
        "dias_semana": dias_semana,
    }


def _extract_series_repeticoes(text: Any) -> Dict[str, str]:
\
\

    match = re.search(r"(\d+)\s*(?:x|de)\s*(\d+)", str(text or ""), flags=re.IGNORECASE)
    if not match:
        return {"series": "", "repeticoes": ""}
    return {"series": match.group(1), "repeticoes": match.group(2)}


def _exercise_prescription(item: Dict[str, Any]) -> str:
    explicit = str(_first(item, "prescricao", default="") or "").strip()
    if explicit:
        return explicit
    series = str(_first(item, "series", default="") or "").strip()
    reps = str(_first(item, "repeticoes", "reps", default="") or "").strip()
    descanso = str(_first(item, "descanso", default="") or "").strip()
    parts: List[str] = []
    if series and reps:
        parts.append(f"{series}x{reps}")
    elif series:
        parts.append(series)
    elif reps:
        parts.append(reps)
    if descanso:
        parts.append(f"{descanso} descanso")
    return " - ".join(parts)


def _exercise_has_media(exercise: Dict[str, Any]) -> bool:
    return bool(
        str(exercise.get("imagem_url") or "").strip()
        or str(exercise.get("video_url") or "").strip()
    )


@_request_memo
def _exercise_media_lookup() -> Dict[str, Dict[str, Any]]:
\
\
\
\
\
\
\
\

    lookup: Dict[str, Dict[str, Any]] = {}
    for exercise in _exercises():
        normalized_name = _normalize_user_text(exercise.get("nome") or "")
        if not normalized_name:
            continue
        atual = lookup.get(normalized_name)
        if atual is None:
            lookup[normalized_name] = exercise
        elif _exercise_has_media(exercise) and not _exercise_has_media(atual):
            lookup[normalized_name] = exercise
    return lookup


def _embed_video_url(url: str) -> str:
\

    value = str(url or "").strip()
    if not value:
        return ""
    youtube_match = re.search(r"(?:youtube\.com/watch\?v=|youtu\.be/)([^&?/]+)", value)
    if youtube_match:
        return f"https://www.youtube.com/embed/{youtube_match.group(1)}"
    if "youtube.com/embed/" in value:
        return value
    vimeo_match = re.search(r"vimeo\.com/(\d+)", value)
    if vimeo_match:
        return f"https://player.vimeo.com/video/{vimeo_match.group(1)}"
    if "player.vimeo.com/video/" in value:
        return value
    return ""


def _extrair_youtube_id(url: str) -> str:
\

    value = str(url or "").strip()
    if not value:
        return ""
    padroes = [
        r"youtu\.be/([A-Za-z0-9_-]{11})",
        r"youtube\.com/watch\?[^ ]*v=([A-Za-z0-9_-]{11})",
        r"youtube\.com/embed/([A-Za-z0-9_-]{11})",
        r"youtube\.com/shorts/([A-Za-z0-9_-]{11})",
        r"youtube\.com/live/([A-Za-z0-9_-]{11})",
    ]
    for padrao in padroes:
        encontrado = re.search(padrao, value)
        if encontrado:
            return encontrado.group(1)
    return ""


def _extrair_drive_id(url: str) -> str:
\

    value = str(url or "").strip()
    if not value:
        return ""
    padroes = [
        r"drive\.google\.com/file/d/([A-Za-z0-9_-]+)",
        r"drive\.google\.com/[^ ]*[?&]id=([A-Za-z0-9_-]+)",
        r"drive\.usercontent\.google\.com/[^ ]*[?&]id=([A-Za-z0-9_-]+)",
        r"docs\.google\.com/[^ ]*[?&]id=([A-Za-z0-9_-]+)",
    ]
    for padrao in padroes:
        encontrado = re.search(padrao, value)
        if encontrado:
            return encontrado.group(1)
    return ""


def _normalizar_imagem_url(url: str) -> str:
\
\
\
\
\
\

    value = str(url or "").strip()
    if not value:
        return ""

    youtube_id = _extrair_youtube_id(value)
    if youtube_id:
        return f"https://img.youtube.com/vi/{youtube_id}/hqdefault.jpg"

    if "drive.google.com" in value or "drive.usercontent.google.com" in value:
        drive_id = _extrair_drive_id(value)
        if drive_id:
            return f"https://drive.google.com/thumbnail?id={drive_id}&sz=w1000"


    return value


def _attach_exercise_media(exercises: List[Dict[str, Any]], media_lookup: Dict[str, Dict[str, Any]]) -> List[Dict[str, Any]]:
    enriched: List[Dict[str, Any]] = []
    for exercise in exercises:
        reference = media_lookup.get(_normalize_user_text(exercise.get("nome") or ""), {})
        enriched.append(
            {
                **exercise,
                "exercicio_id": reference.get("id", exercise.get("exercicio_id", "")),
                "imagem_url": _first(exercise, "imagem_url", default=_first(reference, "imagem_url", default="")),
                "video_url": _first(exercise, "video_url", default=_first(reference, "video_url", default="")),
            }
        )
    return enriched


LEGACY_TRAINING_NOTES_MARKER = "\n\n--- OBSERVACOES DO TREINO ---\n"


def _split_legacy_training_observacao(value: Any) -> Dict[str, str]:
    text = str(value or "").strip()
    if not text:
        return {"exercicios_raw": "", "observacoes": ""}
    if LEGACY_TRAINING_NOTES_MARKER in text:
        exercises_raw, notes = text.split(LEGACY_TRAINING_NOTES_MARKER, 1)
        return {"exercicios_raw": exercises_raw.strip(), "observacoes": notes.strip()}
    return {"exercicios_raw": text, "observacoes": ""}


def _build_legacy_training_observacao(exercicios_raw: Any, observacoes: Any) -> str:
    exercises_text = str(exercicios_raw or "").strip()
    notes_text = str(observacoes or "").strip()
    if exercises_text and notes_text:
        return f"{exercises_text}{LEGACY_TRAINING_NOTES_MARKER}{notes_text}"
    return exercises_text or notes_text


LEGACY_TRAINING_ARCHIVE_MARKER = "\n\n--- ARQUIVADO PELO PERSONAL EM "


def _split_legacy_training_archive(value: Any) -> Dict[str, Any]:
\

    text = str(value or "")
    if LEGACY_TRAINING_ARCHIVE_MARKER not in text:
        return {"conteudo": text, "arquivado": False, "arquivado_em": ""}
    conteudo, marcador = text.split(LEGACY_TRAINING_ARCHIVE_MARKER, 1)
    arquivado_em = marcador.strip().rstrip("-").strip()
    return {"conteudo": conteudo, "arquivado": True, "arquivado_em": arquivado_em}


def _mark_legacy_training_archived(value: Any) -> str:
    conteudo = _split_legacy_training_archive(value)["conteudo"]
    return f"{conteudo}{LEGACY_TRAINING_ARCHIVE_MARKER}{datetime.utcnow().isoformat()} ---"


def _parse_exercises(raw: Any) -> List[Dict[str, Any]]:
    if isinstance(raw, list):
        parsed_items: List[Dict[str, Any]] = []
        for index, item in enumerate(raw, start=1):
            if isinstance(item, dict):
                name = _first(item, "nome", "name", "exercicio", default="").strip()
                if not name:
                    continue
                series = _first(item, "series", default="")
                repeticoes = _first(item, "repeticoes", "reps", default="")
                prescricao = _exercise_prescription(item)
                if not series and not repeticoes:
                    extraido = _extract_series_repeticoes(prescricao)
                    series = extraido["series"]
                    repeticoes = extraido["repeticoes"]
                parsed_items.append(
                    {
                        "id": _first(item, "id", default=f"ex-{index}"),
                        "nome": name,
                        "series": series,
                        "repeticoes": repeticoes,
                        "carga": _first(item, "carga", default=""),
                        "descanso": _first(item, "descanso", default=""),
                        "prescricao": prescricao,
                        "status": _first(item, "status", default="Pendente"),
                        "dias_semana": [dia for dia in DIAS_SEMANA if dia in (_first(item, "dias_semana", default=[]) or [])],
                    }
                )
            else:
                parsed_line = _split_exercise_line(item)
                if parsed_line["nome"]:
                    extraido = _extract_series_repeticoes(parsed_line["prescricao"])
                    parsed_items.append(
                        {
                            "id": f"ex-{index}",
                            "nome": parsed_line["nome"],
                            "series": extraido["series"],
                            "repeticoes": extraido["repeticoes"],
                            "carga": parsed_line["carga"],
                            "descanso": parsed_line["descanso"],
                            "prescricao": parsed_line["prescricao"],
                            "status": "Pendente",
                            "dias_semana": parsed_line["dias_semana"],
                        }
                    )
        return parsed_items
    else:
        text = str(raw or "").replace("\r", "\n")
        text = text.replace(";", "\n").replace("|", "\n")
        items = [part.strip() for part in text.split("\n") if part.strip()]
    parsed: List[Dict[str, Any]] = []
    for index, item in enumerate(items, start=1):
        parsed_line = _split_exercise_line(item)
        extraido = _extract_series_repeticoes(parsed_line["prescricao"])
        parsed.append(
            {
                "id": f"ex-{index}",
                "nome": parsed_line["nome"],
                "series": extraido["series"],
                "repeticoes": extraido["repeticoes"],
                "carga": parsed_line["carga"],
                "descanso": parsed_line["descanso"],
                "prescricao": parsed_line["prescricao"],
                "status": "Pendente",
                "dias_semana": parsed_line["dias_semana"],
            }
        )
    return parsed


def _linhas_exercicios_raw(raw: Any) -> Optional[List[str]]:
\
\
\
\
\
\
\
\

    if isinstance(raw, list):
        if any(isinstance(item, dict) for item in raw):
            return None
        return [str(item or "") for item in raw]
    texto = str(raw or "").replace("\r", "\n").replace(";", "\n").replace("|", "\n")
    return [parte.strip() for parte in texto.split("\n") if parte.strip()]


def _sanitizar_carga(valor: Any) -> str:
\
\
\
\
\

    texto = str(valor or "")
    for separador in ("::", ";", "|", "\r", "\n"):
        texto = texto.replace(separador, " ")
    return " ".join(texto.split())[:40]


def _definir_carga_exercicio(raw: Any, exercicio_id: str, carga: Any) -> Optional[Dict[str, Any]]:
\
\
\
\
\
\

    linhas = _linhas_exercicios_raw(raw)
    if linhas is None:
        return None
    match = re.match(r"^ex-(\d+)$", str(exercicio_id or "").strip())
    if not match:
        return None
    posicao = int(match.group(1)) - 1
    if posicao < 0 or posicao >= len(linhas):
        return None

    segmentos = [parte.strip() for parte in str(linhas[posicao]).split("::")]
    while len(segmentos) < 2:
        segmentos.append("")
    valor = _sanitizar_carga(carga)
    segmentos[1] = valor

    while len(segmentos) > 1 and not segmentos[-1]:
        segmentos.pop()

    novas = list(linhas)
    novas[posicao] = " :: ".join(segmentos).strip()
    return {"linhas": novas, "carga": valor}


_SERIES_REPS_RE = re.compile(r"\d+\s*(?:x|de)\s*\d+(?:\s*(?:-|a|/)\s*\d+)?", re.IGNORECASE)


def _definir_series_reps_exercicio(
    raw: Any, exercicio_id: str, series: Any, repeticoes: Any
) -> Optional[Dict[str, Any]]:
\
\
\
\
\
\
\

    try:
        series_n = int(str(series or "").strip())
        reps_n = int(str(repeticoes or "").strip())
    except (TypeError, ValueError):
        return None
    if not (1 <= series_n <= 20 and 1 <= reps_n <= 100):
        return None

    linhas = _linhas_exercicios_raw(raw)
    if linhas is None:
        return None
    match = re.match(r"^ex-(\d+)$", str(exercicio_id or "").strip())
    if not match:
        return None
    posicao = int(match.group(1)) - 1
    if posicao < 0 or posicao >= len(linhas):
        return None

    segmentos = [parte.strip() for parte in str(linhas[posicao]).split("::")]
    partes = _split_exercise_line(segmentos[0])
    if not partes["nome"]:
        return None
    novo = f"{series_n}x{reps_n}"
    prescricao = partes["prescricao"]
    if _SERIES_REPS_RE.search(prescricao):
        prescricao = _SERIES_REPS_RE.sub(novo, prescricao, count=1)
    else:
        prescricao = f"{novo} - {prescricao}" if prescricao else novo
    segmentos[0] = f"{partes['nome']} - {prescricao}"

    novas = list(linhas)
    novas[posicao] = " :: ".join(segmentos).strip()
    return {"linhas": novas, "series": str(series_n), "repeticoes": str(reps_n)}


DIAS_SEMANA = ["segunda", "terca", "quarta", "quinta", "sexta", "sabado", "domingo"]
DIAS_SEMANA_LABELS = {
    "segunda": "Segunda",
    "terca": "Terça",
    "quarta": "Quarta",
    "quinta": "Quinta",
    "sexta": "Sexta",
    "sabado": "Sábado",
    "domingo": "Domingo",
}


def _dia_semana_hoje() -> str:
\
\
\
\
\
\
\
\
\

    return DIAS_SEMANA[_agora_local().weekday()]


def _exercicio_e_hoje(exercicio: Dict[str, Any], hoje: Optional[str] = None) -> bool:
    hoje = hoje or _dia_semana_hoje()
    dias = exercicio.get("dias_semana") or []
    return not dias or hoje in dias


def _treino_e_hoje(treino: Dict[str, Any], hoje: Optional[str] = None) -> bool:
\
\
\
\
\

    hoje = hoje or _dia_semana_hoje()
    dias_treino = [dia for dia in DIAS_SEMANA if dia in (treino.get("dias_semana") or [])]
    if dias_treino:
        return hoje in dias_treino
    exercicios = treino.get("exercicios_lista") or []
    if not exercicios:
        return True
    return any(_exercicio_e_hoje(exercicio, hoje) for exercicio in exercicios)


def _treinos_relevantes_hoje(treinos_lista: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    hoje = _dia_semana_hoje()
    return [treino for treino in treinos_lista if _treino_e_hoje(treino, hoje)]


def _treino_relevante_hoje(treinos_lista: List[Dict[str, Any]]) -> Dict[str, Any]:
    relevantes = _treinos_relevantes_hoje(treinos_lista)
    return relevantes[0] if relevantes else {}


def _filtrar_exercicios_hoje(treino: Dict[str, Any]) -> Dict[str, Any]:
    if not treino:
        return {}
    hoje = _dia_semana_hoje()
    exercicios_hoje = [ex for ex in (treino.get("exercicios_lista") or []) if _exercicio_e_hoje(ex, hoje)]
    return {
        **treino,
        "exercicios_lista": exercicios_hoje,
        "exercicios": exercicios_hoje,
        "total_exercicios": len(exercicios_hoje),
    }


@_request_memo
def _trainings(aluno_id: Optional[str] = None) -> List[Dict[str, Any]]:
    rows = _load_rows(
        TABLE_TREINOS,
        filters={"aluno_id": aluno_id} if aluno_id else None,
        order="created_at",
        desc=True,
    )
    alunos_por_id = {row["id"]: row for row in _students()}
    exercise_media = _exercise_media_lookup()
    visible_aluno_ids = set(alunos_por_id)
    normalized: List[Dict[str, Any]] = []
    for row in rows:
        row_aluno_id = str(_first(row, "aluno_id", default=""))
        if row_aluno_id and row_aluno_id not in visible_aluno_ids:
            continue
        exercises_raw = _first(row, "exercicios_raw", "exercicios", default="")
        legacy_observacao_bruta = _first(row, "observacao", default="")
        archive_info = _split_legacy_training_archive(legacy_observacao_bruta)
        legacy_observacao = archive_info["conteudo"]
        legacy_training = _split_legacy_training_observacao(legacy_observacao)
        if not exercises_raw and legacy_observacao:
            exercises_raw = legacy_training["exercicios_raw"]
        exercises = _attach_exercise_media(_parse_exercises(exercises_raw), exercise_media)
        for exercicio in exercises:
            exercicio["dias_semana_labels"] = [DIAS_SEMANA_LABELS[dia] for dia in (exercicio.get("dias_semana") or []) if dia in DIAS_SEMANA_LABELS]
        observacoes = _first(row, "observacoes", "notes", default="") or legacy_training["observacoes"]
        aluno_ref = alunos_por_id.get(row_aluno_id, {})
        status_bruto = _first(row, "status", default="") or ("arquivado" if archive_info["arquivado"] else "ativo")
        normalized.append(
            {
                **row,
                "id": row.get("id", ""),
                "nome": _first(row, "nome", "name", "descricao", default="Treino"),
                "aluno_id": _first(row, "aluno_id", default=""),
                "aluno_nome": _first(row, "aluno_nome", default=aluno_ref.get("nome", "Aluno")),
                "status": _human_status(status_bruto),
                "grupo_muscular": _first(row, "grupo_muscular", default="Treino personalizado"),

                "dias_semana": [dia for dia in DIAS_SEMANA if dia in (_first(row, "dias_semana", default=[]) or [])],
                "dias_semana_labels": [DIAS_SEMANA_LABELS[dia] for dia in DIAS_SEMANA if dia in (_first(row, "dias_semana", default=[]) or [])],
                "observacoes": observacoes,
                "exercicios_raw": exercises_raw,
                "exercicios": exercises,
                "exercicios_lista": exercises,
                "total_exercicios": _to_int(_first(row, "total_exercicios", default=len(exercises))) or len(exercises),
                "atualizado_em_raw": _first(row, "updated_at", default="") or archive_info["arquivado_em"] or _first(row, "created_at", "data_criacao"),
                "atualizado_em": _fmt_date(_first(row, "updated_at", default="") or archive_info["arquivado_em"] or _first(row, "created_at", "data_criacao")),
                "video_url": _first(row, "video_url", default=""),
                "exportar_pdf_url": url_for("exportar_treino_pdf", treino_id=row.get("id", "")) if row.get("id") else "",
                "exportar_pdf_aluno_url": url_for("exportar_treino_pdf_aluno", treino_id=row.get("id", "")) if row.get("id") else "",
            }
        )
    if aluno_id:
        aluno_id_normalized = str(aluno_id)
        normalized = [
            treino
            for treino in normalized
            if str(treino.get("aluno_id", "")) == aluno_id_normalized
        ]
    return normalized


def _parse_local_iso(value: Any) -> Optional[datetime]:

    texto = str(value or "").strip()
    if not texto:
        return None
    texto = texto.replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(texto)
    except ValueError:
        return None
    if dt.tzinfo is not None:
        try:
            from zoneinfo import ZoneInfo

            dt = dt.astimezone(ZoneInfo(APP_TIMEZONE)).replace(tzinfo=None)
        except Exception:
            dt = (dt.astimezone(timezone.utc) - timedelta(hours=3)).replace(tzinfo=None)
    return dt


def _fmt_duracao(segundos: Any) -> str:
    try:
        total = int(segundos or 0)
    except (TypeError, ValueError):
        total = 0
    if total <= 0:
        return ""
    minutos, seg = divmod(total, 60)
    horas, minutos = divmod(minutos, 60)
    if horas:
        return f"{horas}h{minutos:02d}min"
    if minutos:
        return f"{minutos} min"
    return f"{seg}s"


def _training_start_map() -> Dict[str, str]:
    data = session.get("execucao_inicio")
    return dict(data) if isinstance(data, dict) else {}


def _training_timer_map() -> Dict[str, Any]:
    data = session.get("execucao_cronometro")
    return dict(data) if isinstance(data, dict) else {}


def _training_timer_state(treino_id: str) -> Dict[str, Any]:
\
\
\
\
\
\
\
\

    tid = str(treino_id or "")
    inicio_iso = _training_start_map().get(tid, "")
    iniciado_em = _parse_local_iso(inicio_iso)
    if not iniciado_em:
        return {"iniciado": False, "rodando": False, "elapsed": 0, "acumulado": 0}
    bruto = _training_timer_map().get(tid)
    if not isinstance(bruto, dict):

        bruto = {"acumulado": 0, "retomado_em": inicio_iso}
    try:
        acumulado = max(0, int(bruto.get("acumulado") or 0))
    except (TypeError, ValueError):
        acumulado = 0
    retomado_em = _parse_local_iso(str(bruto.get("retomado_em") or ""))
    elapsed = acumulado
    if retomado_em:
        elapsed += max(0, int((_agora_local() - retomado_em).total_seconds()))
    return {"iniciado": True, "rodando": bool(retomado_em), "elapsed": elapsed, "acumulado": acumulado}


def _training_timer_write(treino_id: str, acumulado: int, retomado_em: str) -> None:
    timers = _training_timer_map()
    try:
        acumulado_int = max(0, int(acumulado or 0))
    except (TypeError, ValueError):
        acumulado_int = 0
    timers[str(treino_id)] = {"acumulado": acumulado_int, "retomado_em": retomado_em or ""}
    session["execucao_cronometro"] = timers
    session.modified = True


def _training_timer_clear(treino_id: str) -> None:
    timers = _training_timer_map()
    timers.pop(str(treino_id), None)
    session["execucao_cronometro"] = timers
    session.modified = True


def _insert_execucao_defensivo(payload: Dict[str, Any]) -> Dict[str, Any]:

    dados = dict(payload)
    result = _insert(TABLE_EXECUCOES, dados)
    for _ in range(8):
        if result["ok"]:
            break
        removida = False
        for coluna in ("registrado_por", "duracao_segundos", "iniciado_em", "concluido_em", "status", "serie_registrada", "exercicio_id"):
            if coluna in dados and _missing_column_error(result.get("error"), coluna):
                dados.pop(coluna, None)
                removida = True
                break
        if not removida:
            break
        result = _insert(TABLE_EXECUCOES, dados)
    return result


def _update_execucao_defensivo(row_id: str, payload: Dict[str, Any]) -> Dict[str, Any]:

    dados = dict(payload)
    result = _update(TABLE_EXECUCOES, row_id, dados)
    for _ in range(8):
        if result["ok"]:
            break
        removida = False
        for coluna in ("registrado_por", "duracao_segundos", "iniciado_em", "concluido_em", "status"):
            if coluna in dados and _missing_column_error(result.get("error"), coluna):
                dados.pop(coluna, None)
                removida = True
                break
        if not removida:
            break
        result = _update(TABLE_EXECUCOES, row_id, dados)
    return result


EXECUCAO_AO_VIVO_EXPIRA_SEGUNDOS = 12 * 3600


def _find_live_execucao(aluno_id: str, treino_id: str) -> Optional[Dict[str, Any]]:
\
\
\
\
\
\
\

    aluno_id = str(aluno_id or "").strip()
    treino_id = str(treino_id or "").strip()
    if not aluno_id or not treino_id:
        return None
    rows = _load_rows(TABLE_EXECUCOES, filters={"aluno_id": aluno_id, "treino_id": treino_id})
    abertas = [
        row for row in rows
        if _slug_status(_first(row, "status", default="")) == "em_andamento"
        and _elapsed_execucao_ao_vivo(row) <= EXECUCAO_AO_VIVO_EXPIRA_SEGUNDOS
    ]
    abertas.sort(key=lambda r: str(_first(r, "iniciado_em", "created_at", default="")), reverse=True)
    return abertas[0] if abertas else None


def _execucao_concluida_recentemente(
    aluno_id: str, treino_id: str, horas: int = 6, *, desde: Optional[datetime] = None
) -> Optional[Dict[str, Any]]:
\
\
\
\
\

    aluno_id = str(aluno_id or "").strip()
    treino_id = str(treino_id or "").strip()
    if not aluno_id or not treino_id:
        return None
    limite = desde if desde is not None else _agora_local() - timedelta(hours=max(1, horas))
    rows = _load_rows(TABLE_EXECUCOES, filters={"aluno_id": aluno_id, "treino_id": treino_id})
    candidatas: List[Dict[str, Any]] = []
    for row in rows:
        if _slug_status(_first(row, "status", default="")) != "concluido":
            continue
        if not _e_conclusao_de_treino(row):
            continue
        fim = _parse_naive_iso(_first(row, "concluido_em", "created_at", default=""))
        if fim and fim >= limite:
            candidatas.append(row)
    candidatas.sort(key=lambda r: str(_first(r, "concluido_em", "created_at", default="")), reverse=True)
    return candidatas[0] if candidatas else None


def _abrir_execucao_ao_vivo(aluno_id: str, treino_id: str, *, registrado_por: str = "") -> Dict[str, Any]:

    existente = _find_live_execucao(aluno_id, treino_id)
    if existente:
        return {"ok": True, "data": existente, "error": None, "ja_existia": True}
    agora = _agora_local().isoformat()
    payload = {
        "aluno_id": aluno_id,
        "treino_id": treino_id,
        "status": "em_andamento",
        "serie_registrada": False,
        "iniciado_em": agora,
        "duracao_segundos": 0,
        "created_at": agora,
    }
    if registrado_por:
        payload["registrado_por"] = registrado_por
    result = _insert_execucao_defensivo(payload)
    result["ja_existia"] = False
    return result


def _elapsed_execucao_ao_vivo(row: Dict[str, Any]) -> int:

    inicio = _parse_naive_iso(_first(row, "iniciado_em", "created_at", default=""))
    if not inicio:
        return 0
    return max(0, int((_agora_local() - inicio).total_seconds()))


@_request_cache
def _treinos_visiveis_por_id() -> Dict[str, Dict[str, Any]]:
\
\
\
\

    return {str(t.get("id")): t for t in _trainings()}


def _live_training_sessions() -> List[Dict[str, Any]]:
\
\
\
\

    alunos_por_id = {str(a.get("id")): a for a in _students()}
    if not alunos_por_id:
        return []


    rows = _load_rows(TABLE_EXECUCOES, filters={"status": "em_andamento"})
    treinos_por_id: Optional[Dict[str, Dict[str, Any]]] = None
    sessoes: List[Dict[str, Any]] = []
    for row in rows:
        if _slug_status(_first(row, "status", default="")) != "em_andamento":
            continue
        aluno_id = str(_first(row, "aluno_id", default=""))
        aluno = alunos_por_id.get(aluno_id)
        if not aluno:
            continue
        treino_id = str(_first(row, "treino_id", default=""))
        if treinos_por_id is None:
            treinos_por_id = _treinos_visiveis_por_id()
        treino_ref = treinos_por_id.get(treino_id, {})
        elapsed = _elapsed_execucao_ao_vivo(row)


        if elapsed > EXECUCAO_AO_VIVO_EXPIRA_SEGUNDOS:
            continue
        inicio_dt = _parse_naive_iso(_first(row, "iniciado_em", "created_at", default=""))
        sessoes.append(
            {
                "id": row.get("id", ""),
                "aluno_id": aluno_id,
                "aluno_nome": aluno.get("nome", "Aluno"),
                "aluno_iniciais": aluno.get("avatar_iniciais") or _initials(aluno.get("nome", "")),
                "treino_id": treino_id,
                "treino_nome": treino_ref.get("nome", "Treino"),
                "iniciado_em_iso": inicio_dt.isoformat() if inicio_dt else "",
                "iniciado_hora": inicio_dt.strftime("%H:%M") if inicio_dt else "",
                "elapsed": elapsed,
                "elapsed_label": _fmt_duracao(elapsed) or "0s",
            }
        )
    sessoes.sort(key=lambda s: s["iniciado_em_iso"], reverse=True)
    return sessoes


def _recent_concluded_sessions(limite: int = 6) -> List[Dict[str, Any]]:
\
\
\
\
\

    alunos_por_id = {str(a.get("id")): a for a in _students()}
    if not alunos_por_id:
        return []
    hoje_data = _hoje_local()
    hoje = hoje_data.isoformat()
    rows = _load_rows(TABLE_EXECUCOES, filters={"status": "concluido"})
    treinos_por_id: Optional[Dict[str, Dict[str, Any]]] = None
    itens: List[Dict[str, Any]] = []
    for row in rows:
        if _slug_status(_first(row, "status", default="")) != "concluido":
            continue
        if not _e_conclusao_de_treino(row):
            continue
        aluno_id = str(_first(row, "aluno_id", default=""))
        aluno = alunos_por_id.get(aluno_id)
        if not aluno:
            continue
        fim_dt = _parse_naive_iso(_first(row, "concluido_em", "created_at", default=""))
        if not fim_dt:
            continue
        feito_pelo_personal = bool(str(_first(row, "registrado_por", default="")).strip())


        ordem_dt = fim_dt
        if fim_dt.date().isoformat() != hoje:
            lancado_dt = _parse_naive_iso(_first(row, "created_at", default=""))
            lancado_hoje = bool(lancado_dt) and lancado_dt.date().isoformat() == hoje
            if not (feito_pelo_personal and lancado_hoje):
                continue
            ordem_dt = lancado_dt
        treino_id = str(_first(row, "treino_id", default=""))
        if treinos_por_id is None:
            treinos_por_id = _treinos_visiveis_por_id()
        treino_ref = treinos_por_id.get(treino_id, {})
        duracao = _first(row, "duracao_segundos", default=0)
        try:
            duracao_int = max(0, int(duracao or 0))
        except (TypeError, ValueError):
            duracao_int = 0
        if fim_dt.date() == hoje_data:
            dia_label = "hoje"
        elif fim_dt.date() == hoje_data - timedelta(days=1):
            dia_label = "ontem"
        else:
            dia_label = fim_dt.strftime("%d/%m/%Y")
        itens.append(
            {
                "id": row.get("id", ""),
                "aluno_id": aluno_id,
                "aluno_nome": aluno.get("nome", "Aluno"),
                "aluno_iniciais": aluno.get("avatar_iniciais") or _initials(aluno.get("nome", "")),
                "treino_nome": treino_ref.get("nome", "Treino"),
                "hora": fim_dt.strftime("%H:%M"),
                "data": fim_dt.date().isoformat(),
                "dia_label": dia_label,
                "e_hoje": dia_label == "hoje",
                "ordem_iso": ordem_dt.isoformat(),
                "duracao_segundos": duracao_int,
                "duracao_minutos": round(duracao_int / 60) if duracao_int else 0,
                "duracao_label": _fmt_duracao(duracao_int) or "sem tempo",
                "origem": "Check-in do personal" if feito_pelo_personal else "Check-in do aluno",
            }
        )
    itens.sort(key=lambda s: s["ordem_iso"], reverse=True)
    return itens[: max(1, limite)]


@_request_memo
def _treino_history(aluno_id: Optional[str] = None) -> List[Dict[str, Any]]:
\
\
\

    if not aluno_id:
        return []
    aluno_id_normalized = str(aluno_id)
    entries: List[Dict[str, Any]] = []

    treinos_por_id = {str(t.get("id")): t for t in _trainings(aluno_id)}
    execucoes = _load_rows(TABLE_EXECUCOES, filters={"aluno_id": aluno_id})
    for row in execucoes:
        if not _e_conclusao_de_treino(row):
            continue
        treino_ref = treinos_por_id.get(str(_first(row, "treino_id", default="")), {})
        data_raw = _first(row, "concluido_em", "created_at", default="")
        inicio_raw = _first(row, "iniciado_em", default="")


        fim_dt = _parse_naive_iso(data_raw)
        inicio_dt = _parse_naive_iso(inicio_raw)
        duracao = _first(row, "duracao_segundos", default=None)
        if duracao in (None, "") and inicio_dt and fim_dt:
            duracao = max(0, int((fim_dt - inicio_dt).total_seconds()))
        hora_dt = inicio_dt or fim_dt

        feito_pelo_personal = bool(str(_first(row, "registrado_por", default="")).strip())
        entries.append(
            {
                "data": data_raw,


                "data_dt": hora_dt,
                "data_label": _fmt_date(data_raw),
                "hora": hora_dt.strftime("%H:%M") if hora_dt else "",
                "duracao": _fmt_duracao(duracao),
                "duracao_segundos": _segundos_ou_zero(duracao),
                "duracao_medida": not feito_pelo_personal,
                "titulo": treino_ref.get("nome", "Treino"),
                "origem": "Check-in do personal" if feito_pelo_personal else "Check-in do aluno",
                "origem_slug": "personal" if feito_pelo_personal else "aluno",
                "treino_id": treino_ref.get("id", ""),


                "execucao_id": str(row.get("id") or ""),
                "fim_data": fim_dt.date().isoformat() if fim_dt else "",
                "fim_hora": fim_dt.strftime("%H:%M") if fim_dt else "",
                "duracao_minutos": round(_segundos_ou_zero(duracao) / 60),
            }
        )

    for row in _schedule_rows():
        if str(row.get("aluno_id", "")) != aluno_id_normalized:
            continue
        if row.get("status_slug") != "concluido":
            continue
        data_raw = row.get("inicio_iso") or ""
        hora_dt = _parse_local_iso(data_raw)


        fim_agenda_dt = _parse_local_iso(row.get("termino_iso") or "")
        duracao_agenda = (
            max(0, int((fim_agenda_dt - hora_dt).total_seconds()))
            if hora_dt and fim_agenda_dt and fim_agenda_dt > hora_dt
            else None
        )
        entries.append(
            {
                "data": data_raw,
                "data_dt": hora_dt,
                "data_label": row.get("data") or _fmt_date(data_raw),
                "hora": hora_dt.strftime("%H:%M") if hora_dt else (row.get("inicio") or ""),


                "duracao": _fmt_duracao(duracao_agenda),
                "duracao_segundos": _segundos_ou_zero(duracao_agenda),
                "duracao_medida": False,
                "titulo": row.get("titulo", "Aula"),
                "origem": "Check-in do personal",
                "origem_slug": "personal",
            }
        )

    entries.sort(key=lambda item: str(item.get("data") or ""), reverse=True)
    return entries


def _segundos_ou_zero(valor: Any) -> int:
    try:
        return max(0, int(valor or 0))
    except (TypeError, ValueError):
        return 0


def _e_conclusao_de_treino(row: Dict[str, Any]) -> bool:
\
\
\
\
\
\

    if row.get("serie_registrada"):
        return False
    return _slug_status(_first(row, "status", default="")) == "concluido"


def _ultima_conclusao_treino(rows: List[Dict[str, Any]]) -> Optional[datetime]:

    marcos = [
        _parse_naive_iso(_first(row, "concluido_em", "created_at", default=""))
        for row in rows
        if _e_conclusao_de_treino(row)
    ]
    marcos = [marco for marco in marcos if marco]
    return max(marcos) if marcos else None


def _exercicios_concluidos(aluno_id: Optional[str], treino_id: str) -> set:
\
\
\
\
\
\
\

    if not aluno_id or not treino_id:
        return set()
    rows = _load_rows(TABLE_EXECUCOES, filters={"aluno_id": aluno_id, "treino_id": treino_id})
    corte = _ultima_conclusao_treino(rows)
    concluidos = set()
    for row in rows:
        exercicio_id = _first(row, "exercicio_id", default="")
        if not exercicio_id or not row.get("serie_registrada"):
            continue
        if corte:
            marcada_em = _parse_naive_iso(_first(row, "created_at", default=""))

            if not marcada_em or marcada_em <= corte:
                continue
        concluidos.add(str(exercicio_id))
    return concluidos


def _treinos_ultima_conclusao(aluno_id: Optional[str]) -> Dict[str, str]:
\

    if not aluno_id:
        return {}
    rows = _load_rows(TABLE_EXECUCOES, filters={"aluno_id": aluno_id, "status": "concluido"})
    ultima: Dict[str, str] = {}
    for row in rows:
        if not _e_conclusao_de_treino(row):
            continue
        treino_id = str(_first(row, "treino_id", default=""))
        if not treino_id:
            continue
        data = str(_first(row, "created_at", default=""))
        if data and (treino_id not in ultima or data > ultima[treino_id]):
            ultima[treino_id] = data
    return ultima


@_request_memo
def _schedule_rows() -> List[Dict[str, Any]]:
    rows = _load_rows(TABLE_AGENDA)
    alunos_por_id = {row["id"]: row for row in _students()}
    visible_aluno_ids = set(alunos_por_id)
    normalized: List[Dict[str, Any]] = []
    for row in rows:
        row_aluno_id = str(_first(row, "aluno_id", default=""))
        if row_aluno_id and row_aluno_id not in visible_aluno_ids:
            continue
        if not row_aluno_id and not _owner_visible_to_current_personal(row):
            continue
        aluno_ref = alunos_por_id.get(row_aluno_id, {})
        status = _slug_status(_first(row, "status", default="pendente"))
        observacao_bruta = _first(row, "observacao", "observacoes", "notes", default="")
        agenda_meta = _parse_agenda_observacao(observacao_bruta)
        observacao = agenda_meta["observacoes"]
        title = _first(
            row,
            "titulo",
            "nome",
            "title",
            default=agenda_meta["titulo"] or (str(observacao).splitlines()[0] if observacao else ("Horario disponivel" if status == "disponivel" else "Aula")),
        )
        start = _first(row, "inicio", "data_hora_inicio", "data_hora", "start_time", "starts_at", default="")
        if not start:
            start = _combine_date_time(_first(row, "data", default=""), _first(row, "hora", default=""))
        end = _first(row, "termino", "data_hora_fim", "end_time", "ends_at", default="")
        if not end and agenda_meta["termino"]:
            end = _combine_date_time(_first(row, "data", default=""), agenda_meta["termino"])
        if start and row.get("hora") and "T" not in str(start):
            start = f"{start}T{str(row.get('hora'))[:5]}"
        if not end:
            end = _default_end_from_start(start)
        google_calendar_url = _first(row, "google_calendar_url", default="")
        if not google_calendar_url and start:
            start_raw = str(start).replace("-", "").replace(":", "").replace("T", "").split(".")[0]
            end_raw = str(end or start).replace("-", "").replace(":", "").replace("T", "").split(".")[0]
            google_calendar_url = f"https://calendar.google.com/calendar/render?action=TEMPLATE&text={title}&dates={start_raw}/{end_raw}"
        start_hour = _fmt_time(start)
        end_hour = _fmt_time(end)
        hours = start_hour if end_hour == "--:--" else f"{start_hour} - {end_hour}"
        normalized.append(
            {
                **row,
                "id": row.get("id", ""),
                "profissional_id": _row_owner_value(row),
                "titulo": title,
                "aluno_id": _first(row, "aluno_id", default=""),
                "aluno_nome": _first(row, "aluno_nome", default=aluno_ref.get("nome", "")),
                "status": _human_status(status),
                "status_slug": status,
                "status_label": _human_status(status),
                "status_class": status,
                "status_classe": status,
                "inicio": start_hour,
                "termino": end_hour,
                "inicio_iso": start,
                "termino_iso": end,
                "data": _fmt_date(start),
                "hora": hours,
                "tipo": _first(row, "tipo", "category", default="Horario disponivel" if status == "disponivel" else "Aula"),
                "observacoes": observacao,
                "google_calendar_url": google_calendar_url,
            }
        )
    return normalized


def _schedule_rows_for_background_jobs(alunos: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    alunos_por_id = {str(row.get("id", "")): row for row in alunos}
    normalized: List[Dict[str, Any]] = []
    for row in _load_rows(TABLE_AGENDA):
        aluno_id = str(_first(row, "aluno_id", default=""))
        aluno_ref = alunos_por_id.get(aluno_id, {})
        status = _slug_status(_first(row, "status", default="pendente"))
        observacao_bruta = _first(row, "observacao", "observacoes", "notes", default="")
        agenda_meta = _parse_agenda_observacao(observacao_bruta)
        title = _first(
            row,
            "titulo",
            "nome",
            "title",
            default=agenda_meta["titulo"] or ("Horario disponivel" if status == "disponivel" else "Aula"),
        )
        start = _first(row, "inicio", "data_hora_inicio", "data_hora", "start_time", "starts_at", default="")
        if not start:
            start = _combine_date_time(_first(row, "data", default=""), _first(row, "hora", default=""))
        raw_date = str(_first(row, "data", default="")).strip() or str(start)[:10]
        normalized.append(
            {
                **row,
                "id": row.get("id", ""),
                "profissional_id": _row_owner_value(row),
                "titulo": title,
                "aluno_id": aluno_id,
                "aluno_nome": _first(row, "aluno_nome", default=aluno_ref.get("nome", "")),
                "status": _human_status(status),
                "status_slug": status,
                "status_classe": status,
                "data": raw_date,
                "hora": _fmt_time(start),
            }
        )
    return normalized


def _assessment_metrics(row: Dict[str, Any]) -> Dict[str, Any]:
\
\
\
\
\
\
\
\
\
\
\
\

    peso = _to_float(_first(row, "peso"))
    altura_m = _altura_em_metros(_first(row, "estatura", "altura"))
    cintura = _to_float(_first(row, "cintura"))
    quadril = _to_float(_first(row, "quadril"))
    sexo = _first(row, "sexo", default="")
    idade = _to_float(_first(row, "idade"))


    dobras = {campo: _to_float(_first(row, campo)) for campo in DOBRAS_TODAS}
    soma_dobras = sum(valor for valor in dobras.values() if valor is not None)


    gordura = _percentual_gordura_ymca(sexo, idade, dobras)
    if gordura is None:
        gordura = _to_float(_first(row, "gordura", "percentual_gordura"))


    gordura_recomendada = _to_float(_first(row, "gordura_recomendada", "gordura_recomendado"))
    if gordura_recomendada is None:
        gordura_recomendada = GORDURA_RECOMENDADA_PADRAO["F" if _e_feminino(sexo) else "M"]

    imc: Optional[float] = None
    if peso and altura_m:
        imc = peso / (altura_m * altura_m)
    if imc is None:


        imc = _to_float(_first(row, "imc"))

    massa_gorda = peso * (gordura / 100) if peso is not None and gordura is not None else None
    massa_magra = peso - massa_gorda if peso is not None and massa_gorda is not None else None
    relacao = cintura / quadril if cintura and quadril else None

    peso_excedente: Optional[float] = None
    carencia_muscular: Optional[float] = None
    peso_ideal: Optional[float] = None
    if peso is not None and gordura is not None and massa_magra is not None:
        peso_excedente = (gordura - gordura_recomendada) * (peso / 100)
        carencia_muscular = (
            (100 - gordura_recomendada) - (100 - gordura)
        ) * (massa_magra / 100)
        peso_ideal = peso - (peso_excedente - carencia_muscular)

    conceito_gordura = _conceito_gordura(gordura, sexo)
    conceito_imc = _conceito_imc(imc)

    def kg(valor: Optional[float]) -> str:
        return f"{valor:.2f} kg".replace(".", ",") if valor is not None else "—"

    return {
        "imc": _fmt_decimal(imc),
        "imc_valor": f"{imc:.2f}" if imc is not None else "",

        "altura": f"{altura_m * 100:.0f} cm" if altura_m else "—",
        "altura_m": f"{altura_m:.2f}".replace(".", ",") if altura_m else "—",
        "gordura": f"{gordura:.2f}%".replace(".", ",") if gordura is not None else "—",
        "gordura_valor": f"{gordura:.2f}" if gordura is not None else "",
        "gordura_recomendada": f"{gordura_recomendada:.0f}%",
        "gordura_recomendada_valor": f"{gordura_recomendada:g}",
        "massa_gorda": kg(massa_gorda),
        "massa_magra": kg(massa_magra),
        "peso_excedente": kg(peso_excedente),
        "carencia_muscular": kg(carencia_muscular),
        "peso_ideal": kg(peso_ideal),
        "classificacao": conceito_imc,
        "classificacao_gordura": conceito_gordura,
        "gordura_nivel": conceito_gordura,
        "soma_dobras": f"{soma_dobras:.1f} mm".replace(".", ",") if soma_dobras else "—",
        "relacao_cq": f"{relacao:.2f}".replace(".", ",") if relacao is not None else "—",
        "conceito_rcq": _conceito_rcq(relacao, sexo, idade),
        "protocolo": "YMCA",
    }


_assessment_metrics_legacy = _assessment_metrics


def _assessment_sort_key(row: Dict[str, Any]) -> tuple:
\
\
\
\
\
\
\

    momento = _parse_naive_iso(_first(row, "created_at", default="")) or datetime.min
    return (momento, str(row.get("id", "")))


@_request_memo
def _assessments(aluno_id: Optional[str] = None) -> List[Dict[str, Any]]:


    rows = _load_rows(TABLE_AVALIACOES, filters={"aluno_id": aluno_id} if aluno_id else None)
    rows = sorted(rows, key=_assessment_sort_key, reverse=True)
    alunos_por_id = {row["id"]: row for row in _students()}
    visible_aluno_ids = set(alunos_por_id)
    normalized: List[Dict[str, Any]] = []
    for row in rows:
        row_aluno_id = str(_first(row, "aluno_id", default=""))
        if row_aluno_id and row_aluno_id not in visible_aluno_ids:
            continue
        aluno_ref = alunos_por_id.get(row_aluno_id, {})
        metrics = _assessment_metrics(row)
        normalized.append(
            {
                **row,
                **metrics,
                "id": row.get("id", ""),
                "aluno_id": _first(row, "aluno_id", default=""),
                "aluno_nome": _first(row, "aluno_nome", default=aluno_ref.get("nome", "Aluno")),
                "peso": f"{_fmt_decimal(_first(row, 'peso'), 1, '0')} kg",

                "altura": metrics["altura"],
                "data": _fmt_date(_first(row, "data", "created_at", "data_avaliacao")),
                "observacoes": _first(row, "observacoes", "observacao", default=""),

                "peso_valor": _first(row, "peso", default=""),


                "estatura_valor": (
                    f"{_altura_em_metros(_first(row, 'estatura', 'altura')) * 100:.0f}"
                    if _altura_em_metros(_first(row, "estatura", "altura"))
                    else _first(row, "estatura", "altura", default="")
                ),
                "idade_valor": _first(row, "idade", default=""),
                "sexo_valor": _first(row, "sexo", default=""),
                "data_valor": _first(row, "data", "data_avaliacao", default=""),
                "observacao_valor": _first(row, "observacoes", "observacao", default=""),
                "editar_url": url_for("editar_avaliacao", avaliacao_id=row.get("id", "")) if row.get("id") else "",
                "excluir_url": url_for("excluir_avaliacao", avaliacao_id=row.get("id", "")) if row.get("id") else "",
                "historico_label": f"Avaliacao {_first(row, 'numero', default='1')}",
                "status_label": metrics["classificacao"],
                "resumo": metrics["classificacao"],
                "objetivo": _first(row, "objetivo", default="Nao informado"),
                "exportar_pdf_url": url_for("exportar_avaliacao_pdf", avaliacao_id=row.get("id", "")) if row.get("id") else "",
                "exportar_pdf_aluno_url": url_for("exportar_avaliacao_pdf_aluno", avaliacao_id=row.get("id", "")) if row.get("id") else "",
            }
        )


    numero_por_aluno: Dict[str, int] = {}
    for item in reversed(normalized):
        chave = str(item.get("aluno_id", ""))
        numero_por_aluno[chave] = numero_por_aluno.get(chave, 0) + 1
        item["numero"] = numero_por_aluno[chave]
        item["historico_label"] = f"Avaliacao {item['numero']}"
    return normalized


def _exercise_sort_value(row: Dict[str, Any]) -> datetime:
    value = _first(row, "created_at", "updated_at", "data_criacao", default="")
    if not value:
        return datetime.min
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        return datetime.min


def _exercise_matches_search(exercicio: Dict[str, Any], search: str) -> bool:
    term = _normalize_user_text(search)
    if not term:
        return True
    searchable = " ".join(
        _normalize_user_text(_first(exercicio, key, default=""))
        for key in ("nome", "grupo_muscular", "descricao")
    )
    return term in searchable


@_request_memo
def _exercises(search: str = "") -> List[Dict[str, Any]]:


    result = _select_all(TABLE_EXERCICIOS, order="created_at", desc=True)
    ordered_by_created_at = result["ok"]
    if not result["ok"] and _missing_column_error(result["error"], "created_at"):
        result = _select_all(TABLE_EXERCICIOS)
        ordered_by_created_at = False
    if not result["ok"]:
        return []
    rows = result["data"]
    grupos_por_id = {str(row.get("id")): row for row in _optional_rows(TABLE_GRUPOS_MUSCULARES)}
    normalized: List[Dict[str, Any]] = []
    for row in rows:
        grupo_ref = grupos_por_id.get(str(_first(row, "grupo_muscular_id", default="")), {})
        normalized.append(
            {
                **row,
                "id": row.get("id", ""),
                "nome": _first(row, "nome", "name", default="Exercicio"),
                "grupo_muscular": _first(row, "grupo_muscular", default=_first(grupo_ref, "nome", default=_first(row, "grupo_muscular_id", default="Nao informado"))),
                "dificuldade": _first(row, "dificuldade", default="Intermediário"),
                "descricao": _first(row, "descricao", "description", default=""),
                "video_url": _first(row, "video_url", "link_execucao", default=""),
                "imagem_url": _first(row, "imagem_url", default=""),
                "created_at": _first(row, "created_at", default=""),
                "criado_por": _first(row, "criado_por", default=""),
                "pode_excluir": _exercise_deletable_by_current_user(row),
            }
        )
    if ordered_by_created_at:
        normalized.sort(key=_exercise_sort_value, reverse=True)
    else:
        normalized.reverse()
    return [item for item in normalized if _exercise_matches_search(item, search)]


def _safe_pdf_filename(text: Any, *, fallback: str = "avaliacao") -> str:
    raw = str(text or "").strip().lower()
    if not raw:
        return fallback
    sanitized = []
    for char in raw:
        if char.isalnum():
            sanitized.append(char)
        elif char in {" ", "-", "_"}:
            sanitized.append("-")
    compact = "".join(sanitized).strip("-")
    while "--" in compact:
        compact = compact.replace("--", "-")
    return compact or fallback


def _avaliacao_pdf_document_legacy(avaliacao: Dict[str, Any]) -> BytesIO:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    buffer = BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=16 * mm,
        rightMargin=16 * mm,
        topMargin=16 * mm,
        bottomMargin=14 * mm,
        title="Laudo de Avaliacao Fisica",
        author=BRAND_NAME,
    )

    styles = getSampleStyleSheet()
    styles.add(ParagraphStyle(name="ConfieKicker", fontName="Helvetica-Bold", fontSize=8, leading=10, textColor=colors.HexColor("#ff5a0a"), spaceAfter=6))
    styles.add(ParagraphStyle(name="ConfieTitle", fontName="Helvetica-Bold", fontSize=24, leading=27, textColor=colors.HexColor("#111111"), spaceAfter=8))
    styles.add(ParagraphStyle(name="ConfieBody", fontName="Helvetica", fontSize=10.5, leading=14, textColor=colors.HexColor("#2d313a")))
    styles.add(ParagraphStyle(name="ConfieSmall", fontName="Helvetica", fontSize=9, leading=12, textColor=colors.HexColor("#5f6674")))
    styles.add(ParagraphStyle(name="ConfieCardLabel", fontName="Helvetica-Bold", fontSize=8, leading=10, textColor=colors.HexColor("#727a89")))
    styles.add(ParagraphStyle(name="ConfieCardValue", fontName="Helvetica-Bold", fontSize=18, leading=21, textColor=colors.HexColor("#111111")))
    styles.add(ParagraphStyle(name="ConfieSection", fontName="Helvetica-Bold", fontSize=15, leading=18, textColor=colors.HexColor("#111111"), spaceAfter=8))

    aluno_nome = _first(avaliacao, "aluno_nome", default="Aluno")
    resumo_cards = [
        ("PESO", _first(avaliacao, "peso", default="—")),
        ("IMC", _first(avaliacao, "imc", default="—")),
        ("% GORDURA", _first(avaliacao, "gordura", default="—")),
        ("MASSA MAGRA", _first(avaliacao, "massa_magra", default="—")),
    ]
    leitura_cards = [
        ("CLASSIFICACAO", _first(avaliacao, "classificacao", default="—")),
        ("% GORDURA", _first(avaliacao, "gordura_nivel", default="—")),
        ("MASSA GORDA", _first(avaliacao, "massa_gorda", default="—")),
        ("PESO IDEAL", _first(avaliacao, "peso_ideal", default="—")),
        ("RISCO C/Q", _first(avaliacao, "conceito_rcq", default="—")),
        ("SOMA DAS DOBRAS", _first(avaliacao, "soma_dobras", default="—")),
    ]
    medidas_cards = [
        ("TRICIPITAL", _first(avaliacao, "tricipital", default="—")),
        ("SUBSCAPULAR", _first(avaliacao, "subscapular", default="—")),
        ("SUPRAILIACA", _first(avaliacao, "suprailiaca", default="—")),
        ("ABDOMINAL", _first(avaliacao, "abdominal", default="—")),
        ("PEITORAL", _first(avaliacao, "peitoral", default="—")),
        ("COXA", _first(avaliacao, "coxa", default="—")),
        ("PERNA", _first(avaliacao, "perna", default="—")),
        ("BRACO DIREITO", _first(avaliacao, "braco_direito", default="—")),
        ("PEITORAL CIRC.", _first(avaliacao, "peitoral_circ", default="—")),
        ("CINTURA", _first(avaliacao, "cintura", default="—")),
        ("QUADRIL", _first(avaliacao, "quadril", default="—")),
        ("COXA DIREITA", _first(avaliacao, "coxa_direita", default="—")),
        ("PERNA DIREITA", _first(avaliacao, "perna_direita", default="—")),
    ]

    story = [
        Paragraph(BRAND_NAME, styles["ConfieKicker"]),
        Paragraph("LAUDO DE AVALIACAO FISICA", styles["ConfieTitle"]),
        Paragraph(
            f"<b>Aluno:</b> {aluno_nome}<br/><b>Data da avaliacao:</b> {_first(avaliacao, 'data', default='—')}<br/><b>Classificacao:</b> {_first(avaliacao, 'classificacao', default='—')}",
            styles["ConfieBody"],
        ),
        Spacer(1, 8),
    ]

    summary_table = Table(
        [[Paragraph(label, styles["ConfieCardLabel"]), Paragraph(value, styles["ConfieCardValue"])] for label, value in resumo_cards],
        colWidths=[38 * mm, 43 * mm],
    )
    summary_table.setStyle(
        TableStyle(
            [
                ("BOX", (0, 0), (-1, -1), 0.7, colors.HexColor("#dadde5")),
                ("INNERGRID", (0, 0), (-1, -1), 0.7, colors.HexColor("#dadde5")),
                ("BACKGROUND", (0, 0), (-1, -1), colors.white),
                ("LEFTPADDING", (0, 0), (-1, -1), 7),
                ("RIGHTPADDING", (0, 0), (-1, -1), 7),
                ("TOPPADDING", (0, 0), (-1, -1), 8),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
            ]
        )
    )
    story.extend([summary_table, Spacer(1, 12)])

    story.append(Paragraph("LEITURA CORPORAL", styles["ConfieSection"]))
    leitura_rows = []
    for index in range(0, len(leitura_cards), 2):
        left = leitura_cards[index]
        right = leitura_cards[index + 1] if index + 1 < len(leitura_cards) else ("", "")
        leitura_rows.append(
            [
                Paragraph(f"<b>{left[0]}</b><br/>{left[1]}", styles["ConfieBody"]),
                Paragraph(f"<b>{right[0]}</b><br/>{right[1]}", styles["ConfieBody"]) if right[0] else "",
            ]
        )
    leitura_table = Table(leitura_rows, colWidths=[86 * mm, 86 * mm])
    leitura_table.setStyle(
        TableStyle(
            [
                ("BOX", (0, 0), (-1, -1), 0.7, colors.HexColor("#dadde5")),
                ("INNERGRID", (0, 0), (-1, -1), 0.7, colors.HexColor("#dadde5")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 8),
                ("RIGHTPADDING", (0, 0), (-1, -1), 8),
                ("TOPPADDING", (0, 0), (-1, -1), 9),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 9),
            ]
        )
    )
    story.extend([leitura_table, Spacer(1, 12)])

    story.append(Paragraph("DOBRAS E PERIMETROS", styles["ConfieSection"]))
    medidas_rows = []
    for index in range(0, len(medidas_cards), 2):
        left = medidas_cards[index]
        right = medidas_cards[index + 1] if index + 1 < len(medidas_cards) else ("", "")
        medidas_rows.append(
            [
                Paragraph(f"<b>{left[0]}</b><br/>{left[1]}", styles["ConfieBody"]),
                Paragraph(f"<b>{right[0]}</b><br/>{right[1]}", styles["ConfieBody"]) if right[0] else "",
            ]
        )
    medidas_table = Table(medidas_rows, colWidths=[86 * mm, 86 * mm])
    medidas_table.setStyle(
        TableStyle(
            [
                ("BOX", (0, 0), (-1, -1), 0.7, colors.HexColor("#dadde5")),
                ("INNERGRID", (0, 0), (-1, -1), 0.7, colors.HexColor("#dadde5")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 8),
                ("RIGHTPADDING", (0, 0), (-1, -1), 8),
                ("TOPPADDING", (0, 0), (-1, -1), 9),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 9),
            ]
        )
    )
    story.extend([medidas_table, Spacer(1, 12)])

    observacoes = _first(avaliacao, "observacoes", default="")
    if observacoes:
        story.append(Paragraph("OBSERVACOES", styles["ConfieSection"]))
        story.append(Paragraph(observacoes.replace("\n", "<br/>"), styles["ConfieBody"]))
        story.append(Spacer(1, 10))

    story.append(Paragraph("Documento gerado pela plataforma CONFIE Personal.", styles["ConfieSmall"]))
    doc.build(story)
    buffer.seek(0)
    return buffer


def _avaliacao_pdf_document(avaliacao: Dict[str, Any], *, para_aluno: bool = False) -> BytesIO:
\
\
\
\
\
\
\

    from reportlab.lib.colors import HexColor
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfbase.pdfmetrics import stringWidth
    from reportlab.pdfgen import canvas

    buffer = BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=A4)
    pdf.setTitle("Laudo de Avaliação Física")
    pdf.setAuthor(BRAND_NAME)

    page_width, page_height = A4
    orange = HexColor("#ff5a0a")
    orange_light = HexColor("#ffb79d")
    brown = HexColor("#a35b38")
    black = HexColor("#111216")
    muted = HexColor("#5d606b")
    border = HexColor("#d4d7de")
    line = HexColor("#111216")

    aluno_nome = _first(avaliacao, "aluno_nome", default="Aluno")
    data_avaliacao = _first(avaliacao, "data", default="—")
    classificacao = _first(avaliacao, "classificacao", default="—")

    def clean(value: Any, default: str = "—") -> str:
        text = str(value if value is not None else "").strip()
        if not text or text in {"â€”", "None"}:
            return default
        return text

    def with_unit(value: Any, unit: str) -> str:
        text = clean(value)
        if text == "—":
            return text
        lower = text.lower()
        if unit.lower() in lower or "%" in lower:
            return text
        return f"{text} {unit}"

    def tracked(text: str) -> str:
        return " ".join(str(text).upper())

    def fit_font(text: str, font_name: str, size: float, max_width: float, min_size: float = 7) -> float:
        current = size
        while current > min_size and stringWidth(text, font_name, current) > max_width:
            current -= 0.5
        return current

    def draw_wrapped_text(text: str, x: float, y: float, width: float, font_size: float, leading: float, color: Any = muted) -> None:
        words = clean(text, "").split()
        if not words:
            return
        pdf.setFillColor(color)
        pdf.setFont("Helvetica", font_size)
        current = ""
        cursor_y = y
        for word in words:
            candidate = f"{current} {word}".strip()
            if stringWidth(candidate, "Helvetica", font_size) <= width:
                current = candidate
                continue
            pdf.drawString(x, cursor_y, current)
            cursor_y -= leading
            current = word
        if current:
            pdf.drawString(x, cursor_y, current)

    def draw_chrome(page_number: int) -> None:
        emitted_at = _agora_local().strftime("%d/%m/%Y, %H:%M")
        pdf.setFillColor(black)
        pdf.setFont("Helvetica", 8)
        pdf.drawString(24, page_height - 22, emitted_at)
        pdf.drawCentredString(page_width / 2, page_height - 22, "Laudo de Avaliação Física")
        pdf.drawString(24, 18, BRAND_NAME)
        pdf.drawRightString(page_width - 24, 18, f"{page_number}/2")

    def draw_box(x: float, y: float, width: float, height: float, stroke: Any = border, stroke_width: float = 0.7) -> None:
        pdf.setStrokeColor(stroke)
        pdf.setLineWidth(stroke_width)
        pdf.rect(x, y, width, height, stroke=1, fill=0)

    def draw_card(x: float, y: float, width: float, height: float, label: str, value: Any, value_size: float = 16) -> None:
        draw_box(x, y, width, height)
        pdf.setFillColor(muted)
        pdf.setFont("Helvetica", 9)
        label_lines = str(label).split("\n")
        for index, label_line in enumerate(label_lines):
            pdf.drawString(x + 12, y + height - 21 - (index * 11), tracked(label_line))

        value_text = clean(value)
        size = fit_font(value_text.replace("\n", " "), "Helvetica-Bold", value_size, width - 24, 8)
        pdf.setFillColor(black)
        pdf.setFont("Helvetica-Bold", size)
        value_y = y + 18 if len(label_lines) == 1 else y + 16
        if "\n" in value_text:
            parts = value_text.split("\n")
            for index, part in enumerate(parts):
                pdf.drawString(x + 12, value_y + (len(parts) - index - 1) * (size + 1), part)
        else:
            if len(label_lines) > 1:
                value_y = y + 11
            pdf.drawString(x + 12, value_y, value_text)

    def draw_table_box(x: float, y: float, width: float, height: float, title: str, rows: List[tuple[str, str]]) -> None:
        draw_box(x, y, width, height)
        pdf.setFillColor(black)
        pdf.setFont("Helvetica-Bold", 18)
        pdf.drawString(x + 13, y + height - 29, title)
        pdf.setFillColor(muted)
        pdf.setFont("Helvetica-Bold", 8.5)
        pdf.drawString(x + 13, y + height - 60, tracked("Medida"))
        pdf.drawString(x + width * 0.62, y + height - 60, tracked("Valor"))
        cursor_y = y + height - 70
        pdf.setStrokeColor(line)
        pdf.setLineWidth(0.7)
        pdf.line(x + 13, cursor_y, x + width - 13, cursor_y)
        pdf.setFillColor(black)
        pdf.setFont("Helvetica", 12.5)
        for label, value in rows:
            cursor_y -= 19
            pdf.drawString(x + 13, cursor_y, label)
            pdf.drawString(x + width * 0.62, cursor_y, clean(value))
            pdf.line(x + 13, cursor_y - 8, x + width - 13, cursor_y - 8)

    resumo_cards = [
        ("PESO", with_unit(_first(avaliacao, "peso", default="—"), "kg")),
        ("IMC", _first(avaliacao, "imc", default="—")),
        ("% GORDURA", _first(avaliacao, "gordura", default="—")),
        ("MASSA MAGRA", with_unit(_first(avaliacao, "massa_magra", default="—"), "kg")),
    ]
    leitura_cards = [
        (
            ("PESO\nEXCEDENTE", with_unit(_first(avaliacao, "peso_excedente", default="—"), "kg"))
            if para_aluno
            else ("CLASSIFICAÇÃO", classificacao)
        ),
        ("% GORDURA", _first(avaliacao, "gordura_nivel", "classificacao_gordura", default="—")),
        ("MASSA GORDA", with_unit(_first(avaliacao, "massa_gorda", default="—"), "kg")),
        ("PESO IDEAL", with_unit(_first(avaliacao, "peso_ideal", default="—"), "kg")),
        ("RISCO C/Q", _first(avaliacao, "conceito_rcq", default="—")),
        ("SOMA DE\nDOBRAS", with_unit(_first(avaliacao, "soma_dobras", default="—"), "mm")),
    ]
    dobras = [
        ("Tricipital", with_unit(_first(avaliacao, "tricipital", default="—"), "mm")),
        ("Subscapular", with_unit(_first(avaliacao, "subscapular", default="—"), "mm")),
        ("Suprailíaca", with_unit(_first(avaliacao, "suprailiaca", default="—"), "mm")),
        ("Abdominal", with_unit(_first(avaliacao, "abdominal", default="—"), "mm")),
        ("Peitoral", with_unit(_first(avaliacao, "peitoral", default="—"), "mm")),
        ("Coxa", with_unit(_first(avaliacao, "coxa", default="—"), "mm")),
        ("Perna", with_unit(_first(avaliacao, "perna", default="—"), "mm")),
    ]
    circunferencias = [
        ("Braço direito", with_unit(_first(avaliacao, "braco_direito", default="—"), "cm")),
        ("Peitoral", with_unit(_first(avaliacao, "peitoral_circ", "peitoral_circunferencia", default="—"), "cm")),
        ("Cintura", with_unit(_first(avaliacao, "cintura", default="—"), "cm")),
        ("Quadril", with_unit(_first(avaliacao, "quadril", default="—"), "cm")),
        ("Coxa direita", with_unit(_first(avaliacao, "coxa_direita", default="—"), "cm")),
        ("Perna direita", with_unit(_first(avaliacao, "perna_direita", default="—"), "cm")),
    ]

    draw_chrome(1)
    draw_box(34, 585, 528, 222)
    pdf.setFillColor(orange)
    pdf.setFont("Helvetica-Bold", 11)
    pdf.drawString(56, 775, "C O N F I E  P E R S O N A L")
    draw_box(275, 760, 266, 25, orange_light, 0.7)
    pdf.setFillColor(brown)
    header_title = "L A U D O  P R O F I S S I O N A L  D E  A V A L I A Ç Ã O  F Í S I C A"
    pdf.setFont("Helvetica-Bold", fit_font(header_title, "Helvetica-Bold", 9.5, 244, 7))
    pdf.drawCentredString(408, 769.5, header_title)
    pdf.setFillColor(black)
    aluno_size = fit_font(str(aluno_nome).upper(), "Helvetica-Bold", 28, 430, 18)
    pdf.setFont("Helvetica-Bold", aluno_size)
    pdf.drawString(56, 723, str(aluno_nome).upper())
    pdf.setFillColor(muted)
    pdf.setFont("Helvetica", 12)
    subtitulo = (
        f"Data da avaliação: {data_avaliacao}"
        if para_aluno
        else f"Data da avaliação: {data_avaliacao} • Classificação: {classificacao}"
    )
    pdf.drawString(56, 702, subtitulo)

    for index, (label, value) in enumerate(resumo_cards):
        draw_card([56, 180, 304, 428][index], 607, 114, 82, label, value, 18)

    draw_box(34, 314, 306, 261)
    pdf.setFillColor(black)
    pdf.setFont("Helvetica-Bold", 18)
    pdf.drawString(47, 546, "DESTAQUES DA AVALIAÇÃO")
    for position, (label, value) in zip([(47, 471), (192, 471), (47, 404), (192, 404), (47, 337), (192, 337)], leitura_cards):
        draw_card(position[0], position[1], 135, 57, label, value, 14)

    draw_box(352, 314, 210, 261)
    pdf.setFillColor(black)
    pdf.setFont("Helvetica-Bold", 18)
    pdf.drawString(365, 546, "FICHA BASE")
    draw_card(365, 452, 72, 77, "IDADE", with_unit(_first(avaliacao, "idade", default="—"), "anos"), 15)
    draw_card(446, 452, 103, 77, "SEXO", _first(avaliacao, "sexo", default="Masculino"), 15)
    draw_card(365, 366, 72, 77, "ALTURA", with_unit(_first(avaliacao, "altura", "estatura", default="—"), "cm"), 15)
    draw_card(446, 366, 103, 77, "PESO", with_unit(_first(avaliacao, "peso", default="—"), "kg"), 15)

    pdf.showPage()
    draw_chrome(2)
    draw_table_box(34, 545, 258, 252, "DOBRAS CUTÂNEAS", dobras)
    draw_table_box(304, 545, 258, 252, "CIRCUNFERÊNCIAS", circunferencias)

    draw_box(34, 397, 258, 135)
    pdf.setFillColor(muted)
    pdf.setFont("Helvetica", 9)
    pdf.drawString(48, 510, tracked("Responsável técnico"))
    pdf.setFillColor(black)
    pdf.setFont("Helvetica-Bold", 18)
    pdf.drawString(48, 482, "CONFIE Personal")
    assinatura_path = STATIC_DIR / "img" / "assinatura-demo-pdf.png"
    if assinatura_path.exists():
        pdf.drawImage(str(assinatura_path), 74, 431, width=150, height=48, mask="auto")
    pdf.setStrokeColor(muted)
    pdf.setLineWidth(0.7)
    pdf.line(48, 444, 278, 444)
    pdf.setFillColor(muted)
    pdf.setFont("Helvetica", 10.5)
    pdf.drawString(48, 426, "Assinatura / carimbo profissional")

    draw_box(304, 397, 258, 135)
    pdf.setFillColor(muted)
    pdf.setFont("Helvetica", 9)
    pdf.drawString(318, 510, tracked("Entrega do laudo"))
    draw_wrapped_text(
        "Documento gerado para acompanhamento da evolução física e apoio ao planejamento de treino.",
        318,
        490,
        212,
        12,
        14,
        muted,
    )
    pdf.setStrokeColor(muted)
    pdf.line(318, 431, 548, 431)
    pdf.setFillColor(muted)
    pdf.setFont("Helvetica", 10.5)
    pdf.drawString(318, 413, f"Data de emissão: {data_avaliacao}")

    pdf.setStrokeColor(line)
    pdf.setLineWidth(0.8)
    pdf.line(34, 382, 562, 382)
    draw_wrapped_text(
        "Este laudo resume as principais métricas coletadas na avaliação física e deve ser interpretado em conjunto com o histórico do aluno, objetivos e acompanhamento profissional.",
        34,
        363,
        528,
        10,
        15,
        muted,
    )

    pdf.save()
    buffer.seek(0)
    return buffer


def _get_or_create_muscle_group_id(nome: Any) -> Optional[str]:
    group_name = str(nome or "").strip()
    if not group_name:
        return None
    if _is_uuid(group_name):
        return group_name
    existing = _select_first_by(TABLE_GRUPOS_MUSCULARES, "nome", group_name)
    if existing["ok"] and existing["data"]:
        return existing["data"].get("id")
    created = _insert(TABLE_GRUPOS_MUSCULARES, {"nome": group_name})
    if created["ok"] and created["data"]:
        return created["data"][0].get("id")
    return None


def _optional_rows(table: str, *, order: Optional[str] = None, desc: bool = False) -> List[Dict[str, Any]]:
\
\
\
\

    if not _ready():
        return []
    result = _select_all(table, order=order, desc=desc)
    return result["data"] if result["ok"] else []


def _message_involves_student(row: Dict[str, Any], aluno_id: str) -> bool:
    row_contato_id = str(_first(row, "contato_id", default="")).strip()
    row_aluno_id = str(_first(row, "aluno_id", default="")).strip()
    return bool(aluno_id and (row_aluno_id == aluno_id or row_contato_id == aluno_id))


def _message_matches_thread(row: Dict[str, Any], aluno_id: str, personal_id: str) -> bool:
    if not _message_involves_student(row, aluno_id):
        return False

    row_contato_id = str(_first(row, "contato_id", default="")).strip()
    row_profissional_id = str(_first(row, "profissional_id", default="")).strip()
    if personal_id and not _is_uuid(personal_id):
        return row_contato_id == aluno_id and not row_profissional_id
    if personal_id:
        return row_profissional_id == personal_id or row_contato_id == personal_id

    return not row_profissional_id


def _message_sort_value(row: Dict[str, Any]) -> datetime:
    value = _first(row, "created_at", default="")
    if not value:
        return datetime.min
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        return datetime.min


def _notify_new_message_safely(recipient: Dict[str, Any], sender_name: str, context: str) -> None:
    if not recipient:
        return
    try:
        result = _send_new_message_email(recipient, sender_name)
        if not result.get("ok"):
            app.logger.warning("Notificacao de nova mensagem nao enviada (%s): %s", context, result.get("error") or result)
    except Exception:
        app.logger.exception("Falha ao notificar nova mensagem (%s)", context)


def _first_personal_recipient(preferred_id: Any = "") -> Dict[str, Any]:
    preferred_id = str(preferred_id or "").strip()
    if preferred_id:
        user = _user_by_id(preferred_id)
        if user and _first(user, "email", default=""):
            return user
    for user in _optional_rows(TABLE_USUARIOS):
        role = _normalize_user_text(_first(user, "tipo_conta", default=""))
        if role in {"personal trainer", "admin", "professor"} and _first(user, "email", default=""):
            return user
    return {}


def _notify_student_booked_class_safely(aluno: Dict[str, Any], compromisso: Dict[str, Any]) -> None:
    try:
        personal = _first_personal_recipient(_first(compromisso, "profissional_id", default=""))
        result = _send_student_booked_class_email(personal, aluno, compromisso) if personal else {"ok": False, "error": "Personal sem e-mail para notificacao."}
        if not result.get("ok"):
            app.logger.warning("Notificacao de aula marcada nao enviada: %s", result.get("error") or result)
    except Exception:
        app.logger.exception("Falha ao notificar aula marcada pelo aluno")


def _notify_overdue_payment_safely(aluno: Dict[str, Any], pagamento: Dict[str, Any]) -> bool:
    try:
        result = _send_overdue_payment_email(aluno, pagamento)
        if not result.get("ok"):
            app.logger.warning("Notificacao de pagamento vencido nao enviada: %s", result.get("error") or result)
            return False
        return True
    except Exception:
        app.logger.exception("Falha ao notificar pagamento vencido")
        return False


def _messages_for_personal(contact_id: Optional[str], busca: str = "") -> Dict[str, Any]:
    contatos = _students()
    termo = busca.strip().lower()
    if termo:
        contatos = [
            contato
            for contato in contatos
            if termo in contato["nome"].lower() or termo in contato["email"].lower()
        ]
    mensagens = _optional_rows(TABLE_MENSAGENS, order="created_at")
    latest_by_contact: Dict[str, datetime] = {}
    for row in mensagens:
        for contato in contatos:
            contato_id = str(contato.get("id", ""))
            if _message_involves_student(row, contato_id):
                latest_by_contact[contato_id] = max(latest_by_contact.get(contato_id, datetime.min), _message_sort_value(row))
    contatos.sort(key=lambda contato: latest_by_contact.get(str(contato.get("id", "")), datetime.min), reverse=True)
    for contato in contatos:
        contato["url"] = url_for("mensagens", contato_id=contato["id"], busca=busca) if busca else url_for("mensagens", contato_id=contato["id"])
    conversa_ativa = next((contato for contato in contatos if contato["id"] == contact_id), contatos[0] if contatos else None)
    filtered: List[Dict[str, Any]] = []
    if conversa_ativa:
        aluno_ativo_id = str(conversa_ativa["id"])
        for row in mensagens:
            if _message_involves_student(row, aluno_ativo_id):
                filtered.append(
                    {
                        "id": row.get("id", ""),
                        "autor": _first(row, "autor_nome", "autor", default="Mensagem"),
                        "texto": _first(row, "texto", "mensagem", default=""),
                        "horario": _fmt_datetime(_first(row, "created_at", default="")),
                        "remetente": "profissional" if str(_first(row, "autor", default="")).strip().lower() == "personal" else "aluno",
                    }
                )
    return {
        "contatos": contatos,
        "conversa_ativa": conversa_ativa or {},
        "mensagens": filtered,
        "ultima_mensagem_id": filtered[-1]["id"] if filtered else "",
        "busca": busca,
    }


def _messages_for_student(contact_id: Optional[str]) -> Dict[str, Any]:
\
\
\
\
\
\
\
\

    aluno = _current_student_row() or {}
    aluno_id = str(_first(aluno, "id", default=_session_user()["id"] or "")).strip()
    mensagens = _optional_rows(TABLE_MENSAGENS, order="created_at")

    contatos: List[Dict[str, Any]] = []
    for contato_uid in _student_contact_personal_ids():
        usuario = _user_by_id(contato_uid)
        if not usuario:
            continue
        contatos.append(
            {
                "id": str(usuario.get("id", "")).strip(),
                "nome": str(_first(usuario, "nome", default="")).strip() or "Personal Trainer",
                "email": str(_first(usuario, "email", default="")).strip().lower(),
                "url": url_for("aluno_mensagens", contato_id=usuario.get("id", "")),
            }
        )
    latest_by_contact: Dict[str, datetime] = {}
    for row in mensagens:
        for contato in contatos:
            contato_id = str(contato.get("id", ""))
            if _message_matches_thread(row, aluno_id, contato_id):
                latest_by_contact[contato_id] = max(latest_by_contact.get(contato_id, datetime.min), _message_sort_value(row))
    contatos.sort(key=lambda contato: latest_by_contact.get(str(contato.get("id", "")), datetime.min), reverse=True)
    if not contact_id:
        newest_contact = next((contato for contato in contatos if latest_by_contact.get(str(contato.get("id", "")))), None)
        if newest_contact:
            contact_id = str(newest_contact.get("id", ""))

    conversa_ativa = next((contato for contato in contatos if contato["id"] == contact_id), contatos[0] if contatos else None)
    filtered: List[Dict[str, Any]] = []
    if conversa_ativa:
        personal_id = str(conversa_ativa["id"])
        for row in mensagens:
            if _message_matches_thread(row, aluno_id, personal_id):
                remetente = "aluno" if str(_first(row, "autor", default="")).strip().lower() == "aluno" else "profissional"
                filtered.append(
                    {
                        "id": row.get("id", ""),
                        "autor": "Você" if remetente == "aluno" else _first(row, "autor_nome", "autor", default=conversa_ativa["nome"]),
                        "texto": _first(row, "texto", "mensagem", default=""),
                        "horario": _fmt_datetime(_first(row, "created_at", default="")),
                        "remetente": remetente,
                    }
                )
    return {
        "contatos": contatos,
        "conversa_ativa": conversa_ativa or {},
        "mensagens": filtered,
        "ultima_mensagem_id": filtered[-1]["id"] if filtered else "",
    }


def _payment_sort_key(row: Dict[str, Any]) -> tuple:
\
\
\
\
\
\

    data = _parse_date_value(_first(row, "data_parcela", "data_recebimento", default="")) or date.min
    criado = str(_first(row, "created_at", "atualizado_em", default="") or "")
    return (data, criado, str(row.get("id", "")))


@_request_cache
def _payment_rows_from_table() -> tuple[str, List[Dict[str, Any]]]:
    usable_table = TABLE_PAGAMENTOS_FALLBACK
    for table in _payment_table_candidates():
        for order_field in ("data_parcela", "atualizado_em", "created_at", None):
            result = _select_all(table, order=order_field, desc=True)
            if result["ok"]:


                linhas = sorted(result["data"], key=_payment_sort_key, reverse=True)
                return table, linhas
            if _missing_table_error(result["error"]):
                break
            if not _missing_column_error(result["error"], order_field or ""):
                usable_table = table
                break
    return usable_table, []


def _payment_table_for_write(row_id: str) -> tuple[str, Optional[Dict[str, Any]]]:
    first_available = TABLE_PAGAMENTOS_FALLBACK
    for table in _payment_table_candidates():
        existing = _select_one(table, row_id)
        if existing["ok"]:
            first_available = table
            if existing["data"]:
                return table, existing["data"]
        elif not _missing_table_error(existing["error"]):
            first_available = table
    return first_available, None


def _insert_payment_status_row(
    payment_table: str,
    status: str,
    aluno_id: str,
    aluno: Dict[str, Any],
    valor: Any = 0,
    data_parcela: Optional[str] = None,
    data_vencimento: Optional[str] = None,
) -> Dict[str, Any]:
    data_lancamento = data_parcela or _hoje_local().isoformat()
    payload = {
        "status_parcela": _payment_status_db(status),
        "data_parcela": data_lancamento,

        "data_vencimento": data_vencimento or data_lancamento,
        "atualizado_em": _agora_local().isoformat(),
        "aluno_id": aluno_id,
        "aluno_nome": aluno.get("nome", ""),
        "email": aluno.get("email", ""),
        "valor": valor or 0,
    }
    if _slug_status(status) == "pago":
        payload["data_recebimento"] = data_lancamento
    result = _insert(payment_table, payload)
    if not result["ok"] and _missing_table_error(result["error"]) and payment_table != TABLE_PAGAMENTOS_FALLBACK:
        payment_table = TABLE_PAGAMENTOS_FALLBACK
        result = _insert(payment_table, payload)
    optional_payment_fields = [
        "data_vencimento",
        "data_recebimento",
        "aluno_nome",
        "email",
        "valor",
        "data_parcela",
        "atualizado_em",
    ]
    while not result["ok"] and _missing_column_error(result["error"]):
        changed = False
        if _missing_column_error(result["error"], "status_parcela") and "status_parcela" in payload:
            payload.pop("status_parcela", None)
            payload["status"] = status
            changed = True
        elif _missing_column_error(result["error"], "status") and "status" in payload:
            payload.pop("status", None)
            changed = True
        else:
            for field in optional_payment_fields:
                if field in payload and _missing_column_error(result["error"], field):
                    payload.pop(field, None)
                    changed = True
                    break
        if not changed:
            break
        result = _insert(payment_table, payload)
    return result


def _payment_due_date(row: Dict[str, Any], planos_aluno: List[Dict[str, Any]]) -> Optional[date]:
\
\
\
\
\

    vencimento = _parse_date_value(_first(row, "data_vencimento", default=""))
    if vencimento:
        return vencimento
    base = _parse_date_value(_first(row, "data_parcela", "data_recebimento", default=""))
    if not base:
        return None
    return base + timedelta(days=_plan_duration_days(planos_aluno[0]) if planos_aluno else 30)


def _effective_payment_status(row: Dict[str, Any], planos_aluno: List[Dict[str, Any]], hoje: Optional[date] = None) -> str:
\
\
\
\
\
\
\
\
\
\

    status = _payment_status_slug(_first(row, "status_parcela", "status", "status_pagamento", default="pendente"))
    if status != "pendente":
        return status
    vencimento = _payment_due_date(row, planos_aluno)
    if vencimento and vencimento < (hoje or _hoje_local()):
        return "atrasado"
    return status


@_request_cache
def _payment_rows() -> List[Dict[str, Any]]:
\
\
\
\
\
\
\
\
\

    payment_table, rows = _payment_rows_from_table()
    alunos = _students()
    planos = _plans()
    alunos_por_id = {str(aluno.get("id", "")): aluno for aluno in alunos}
    planos_por_aluno = {row["id"]: row["planos"] for row in _student_plan_rows(alunos, planos)}
    hoje = _hoje_local()

    normalized: List[Dict[str, Any]] = []
    for row in rows:
        aluno_id = str(_first(row, "aluno_id", default=""))
        aluno = alunos_por_id.get(aluno_id)
        if not aluno:

            continue
        row_id = str(row.get("id") or "")
        if not row_id:
            continue

        planos_aluno = planos_por_aluno.get(aluno_id, [])
        status = _effective_payment_status(row, planos_aluno, hoje)
        status_gravado = _payment_status_slug(_first(row, "status_parcela", "status", "status_pagamento", default="pendente"))
        data_lancamento = _parse_date_value(_first(row, "data_parcela", "data_recebimento", default=""))
        vencimento = _payment_due_date(row, planos_aluno)
        valor = _payment_amount(row, planos_aluno)

        normalized.append(
            {
                **row,
                "id": row_id,
                "aluno_id": aluno_id,
                "aluno_nome": _first(row, "aluno_nome", default=aluno.get("nome", "Aluno")),
                "email": _first(row, "email", default=aluno.get("email", "")),
                "planos": planos_aluno,
                "plano_resumo": ", ".join(plano["nome"] for plano in planos_aluno) or "Sem plano",
                "status": status,
                "status_gravado": status_gravado,
                "atrasado_automatico": status == "atrasado" and status_gravado == "pendente",
                "status_label": _human_status(status).upper(),
                "status_color": "paid" if status == "pago" else "pending" if status == "pendente" else "late",
                "valor": valor,
                "valor_formatado": _currency(valor),
                "valor_input": f"{valor:.2f}".replace(".", ",") if valor else "",
                "sem_valor": valor <= 0,
                "data": _fmt_date(data_lancamento.isoformat()) if data_lancamento else "Sem data",
                "data_input": data_lancamento.isoformat() if data_lancamento else "",
                "data_sort": data_lancamento.isoformat() if data_lancamento else "",
                "mes": data_lancamento.strftime("%Y-%m") if data_lancamento else "",
                "vencimento": _fmt_date(vencimento.isoformat()) if vencimento else "",
                "vencimento_input": vencimento.isoformat() if vencimento else "",
                "dias_atraso": (hoje - vencimento).days if (vencimento and status == "atrasado") else 0,
                "alterar_status_url": url_for("alterar_status_pagamento", pagamento_id=row_id),
                "editar_url": url_for("editar_pagamento", pagamento_id=row_id),
                "excluir_url": url_for("excluir_pagamento", pagamento_id=row_id),
                "payment_table": payment_table,
            }
        )
    return normalized


def _student_financial_context(aluno: Dict[str, Any]) -> Dict[str, Any]:
    aluno_id = str(aluno.get("id") or "").strip()
    _, raw_payment_rows = _payment_rows_from_table()
    pagamentos_raw = [item for item in raw_payment_rows if aluno_id and str(_first(item, "aluno_id", default="")) == aluno_id]
    pagamentos_normalizados = [item for item in _payment_rows() if aluno_id and str(item.get("aluno_id", "")) == aluno_id]
    pagamentos_ordenados_todos = sorted(
        pagamentos_raw or pagamentos_normalizados,
        key=lambda item: _parse_date_value(_first(item, "data_recebimento", "data_parcela", "atualizado_em", "created_at", default="")) or date.min,
        reverse=True,
    )
    pagamento_referencia = pagamentos_ordenados_todos[0] if pagamentos_ordenados_todos else {}
    planos_aluno = pagamento_referencia.get("planos", []) if pagamento_referencia else []
    if not planos_aluno and pagamentos_normalizados:
        planos_aluno = pagamentos_normalizados[0].get("planos", [])
    if not planos_aluno and aluno_id:
        plano_row = next((item for item in _student_plan_rows([aluno], _plans()) if str(item.get("id", "")) == aluno_id), {})
        planos_aluno = plano_row.get("planos", [])
    plano_atual = planos_aluno[0] if planos_aluno else {}
    tem_plano_ativo = bool(plano_atual)

    def _pagamento_significativo(item: Dict[str, Any]) -> bool:
        valor_raw = _first(item, "valor", "preco", default=0)
        if _money_to_float(valor_raw) > 0:
            return True

        if not tem_plano_ativo:
            return False
        status_item = _payment_status_slug(_first(item, "status", "status_parcela", "status_pagamento", default=""))
        data_item = _parse_date_value(_first(item, "data_recebimento", "data_parcela", "atualizado_em", "created_at", default=""))
        return bool(data_item and status_item in {"pago", "pendente", "atrasado"})

    pagamentos_ordenados = [item for item in pagamentos_ordenados_todos if _pagamento_significativo(item)]
    pagamento_atual = pagamentos_ordenados[0] if pagamentos_ordenados else {}

    status = "sem-plano" if not tem_plano_ativo else _payment_status_slug(_first(pagamento_atual, "status", "status_parcela", "status_pagamento", default="pendente"))
    status_label_map = {
        "pago": "Em dia",
        "pendente": "Pagamento pendente",
        "atrasado": "Pagamento vencido",
        "sem-plano": "Sem plano ativo",
    }
    situacao_label_map = {
        "pago": "Em dia",
        "pendente": "Pendente",
        "atrasado": "Atrasado",
        "sem-plano": "Sem contrato",
    }
    data_base = _parse_date_value(_first(pagamento_atual, "data_recebimento", "data_parcela", "atualizado_em", "created_at", default=""))
    try:
        duracao_dias = max(1, int(_first(plano_atual, "duracao_dias", default=30) or 30))
    except (TypeError, ValueError):
        duracao_dias = 30
    vencimento = data_base + timedelta(days=duracao_dias) if data_base and plano_atual else None
    dias_para_vencer = (vencimento - _hoje_local()).days if vencimento else None

    historico = []
    total_pago = 0.0
    pagamentos_pagos = 0
    for item in pagamentos_ordenados:
        item_status = _payment_status_slug(_first(item, "status", "status_parcela", "status_pagamento", default="pendente"))
        valor_raw = _first(item, "valor", "preco", default=_first(plano_atual, "preco_valor", default=0))
        if item_status == "pago":
            pagamentos_pagos += 1
            total_pago += _money_to_float(valor_raw)
        historico.append(
            {
                "data": _fmt_date(_first(item, "data_recebimento", "data_parcela", "atualizado_em", "created_at", default="")) or "Sem data",
                "descricao": _first(item, "plano_resumo", default=_first(plano_atual, "nome", default="Plano")),
                "valor": _currency(valor_raw),
                "status": item_status,
                "status_label": status_label_map.get(item_status, _human_status(item_status)),
            }
        )

    plano_valor = _first(plano_atual, "preco_valor", default=_first(pagamento_atual, "valor", default=0))
    personal_responsavel = _student_personal_name(aluno)
    return {
        "plano_atual": plano_atual,
        "plano_nome": _first(plano_atual, "nome", default="Não definido"),
        "plano_nome_card": _first(plano_atual, "nome", default="Nenhum plano ativo"),
        "plano_descricao": _first(plano_atual, "descricao", default="Entre em contato com seu personal para confirmar seu plano."),
        "plano_valor": _currency(plano_valor),
        "plano_periodo": f"{duracao_dias} dias" if plano_atual else "Sem período definido",
        "plano_tem_ativo": tem_plano_ativo,
        "personal_responsavel": personal_responsavel,
        "contrato_status_label": "Contrato ativo" if tem_plano_ativo else "Sem contrato",
        "situacao_financeira_label": situacao_label_map.get(status, _human_status(status)),
        "status_financeiro": status,
        "status_financeiro_label": status_label_map.get(status, _human_status(status)),
        "status_financeiro_classe": "pago" if status == "pago" else "atrasado" if status == "atrasado" else "sem-plano" if status == "sem-plano" else "pendente",
        "proximo_pagamento": {
            "valor": _currency(plano_valor),
            "vencimento": _fmt_date(vencimento.isoformat()) if vencimento else "a definir",
            "dias_para_vencer": dias_para_vencer,
            "status": "Vencido" if dias_para_vencer is not None and dias_para_vencer < 0 else "A vencer" if vencimento else "a definir",
        },
        "historico_pagamentos": historico,
        "mensalidades_pagas": [item for item in historico if item["status"] == "pago"],
        "mensalidades_pagas_pdf_url": url_for("exportar_financeiro_aluno_pdf"),
        "total_pago": _currency(total_pago),
        "total_pagamentos": len(historico),
        "total_pagamentos_pagos": pagamentos_pagos,
    }


def _student_personal_name(aluno: Dict[str, Any]) -> str:
    owner_id = _student_owner_value(aluno)
    if owner_id:
        result = _select_one(TABLE_USUARIOS, owner_id)
        if result["ok"] and result["data"]:
            return _first(result["data"], "nome", "name", "email", default="Personal responsável")
    return _first(aluno, "profissional_nome", "personal_nome", "responsavel", default="Não definido")


def _student_financial_pdf_document(aluno: Dict[str, Any], contexto: Dict[str, Any]) -> BytesIO:
    from reportlab.lib.colors import HexColor
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.units import mm
    from reportlab.pdfgen import canvas

    buffer = BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=A4)
    pdf.setTitle("Mensalidades pagas")
    pdf.setAuthor(BRAND_NAME)

    width, height = A4
    margin = 18 * mm
    orange = HexColor("#ff6b00")
    black = HexColor("#111111")
    muted = HexColor("#6b7280")
    line = HexColor("#e5e7eb")
    soft = HexColor("#f5f5f5")

    def draw_header() -> float:
        pdf.setFillColor(orange)
        pdf.rect(0, height - 34 * mm, width, 34 * mm, fill=1, stroke=0)
        pdf.setFillColor(HexColor("#ffffff"))
        pdf.setFont("Helvetica-Bold", 18)
        pdf.drawString(margin, height - 15 * mm, BRAND_NAME)
        pdf.setFont("Helvetica", 10)
        pdf.drawString(margin, height - 23 * mm, "Mensalidades pagas")
        pdf.drawRightString(width - margin, height - 15 * mm, _agora_local().strftime("%d/%m/%Y"))
        return height - 48 * mm

    def draw_pair(label: str, value: Any, x: float, y: float, w: float) -> None:
        pdf.setFillColor(muted)
        pdf.setFont("Helvetica", 7.5)
        pdf.drawString(x, y, str(label).upper())
        pdf.setFillColor(black)
        pdf.setFont("Helvetica-Bold", 10)
        pdf.drawString(x, y - 12, str(value or "Não definido")[:42])

    y = draw_header()
    card_h = 35 * mm
    pdf.setFillColor(soft)
    pdf.rect(margin, y - card_h, width - (2 * margin), card_h, fill=1, stroke=0)
    col_w = (width - (2 * margin) - 12 * mm) / 2
    draw_pair("Aluno", _first(aluno, "nome", default="Aluno"), margin + 5 * mm, y - 10 * mm, col_w)
    draw_pair("Personal responsável", contexto.get("personal_responsavel"), margin + col_w + 10 * mm, y - 10 * mm, col_w)
    draw_pair("Plano", contexto.get("plano_nome_card"), margin + 5 * mm, y - 25 * mm, col_w)
    draw_pair("Total pago", contexto.get("total_pago"), margin + col_w + 10 * mm, y - 25 * mm, col_w)

    y -= card_h + 14 * mm
    pdf.setFillColor(black)
    pdf.setFont("Helvetica-Bold", 14)
    pdf.drawString(margin, y, "Mensalidades pagas")
    y -= 9 * mm

    headers = ["Data", "Descrição", "Valor", "Status"]
    col_x = [margin, margin + 34 * mm, margin + 112 * mm, margin + 145 * mm]
    pdf.setFillColor(black)
    pdf.rect(margin, y - 7 * mm, width - (2 * margin), 9 * mm, fill=1, stroke=0)
    pdf.setFillColor(HexColor("#ffffff"))
    pdf.setFont("Helvetica-Bold", 8.5)
    for idx, header in enumerate(headers):
        pdf.drawString(col_x[idx] + 2 * mm, y - 4.5 * mm, header)
    y -= 11 * mm

    mensalidades = contexto.get("mensalidades_pagas") or []
    if not mensalidades:
        pdf.setFillColor(muted)
        pdf.setFont("Helvetica", 10)
        pdf.drawString(margin, y, "Nenhuma mensalidade paga encontrada para este aluno.")
    else:
        pdf.setFont("Helvetica", 8.8)
        for item in mensalidades:
            if y < 25 * mm:
                pdf.showPage()
                y = draw_header()
            pdf.setFillColor(black)
            pdf.drawString(col_x[0] + 2 * mm, y, str(item.get("data", ""))[:14])
            pdf.drawString(col_x[1] + 2 * mm, y, str(item.get("descricao", ""))[:42])
            pdf.drawString(col_x[2] + 2 * mm, y, str(item.get("valor", ""))[:18])
            pdf.drawString(col_x[3] + 2 * mm, y, str(item.get("status_label", ""))[:18])
            pdf.setStrokeColor(line)
            pdf.line(margin, y - 3 * mm, width - margin, y - 3 * mm)
            y -= 8 * mm

    pdf.setFillColor(muted)
    pdf.setFont("Helvetica", 7.5)
    pdf.drawCentredString(width / 2, 12 * mm, f"{BRAND_NAME} - Documento gerado em {_agora_local().strftime('%d/%m/%Y %H:%M')}")
    pdf.save()
    buffer.seek(0)
    return buffer


def _parse_date_value(value: Any) -> Optional[date]:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).date()
    except ValueError:
        try:
            return datetime.strptime(text[:10], "%Y-%m-%d").date()
        except ValueError:
            return None


LANCAMENTO_ANOS_PASSADO = 10
LANCAMENTO_ANOS_FUTURO = 2


def _parse_duracao_dias(valor: Any) -> tuple[Optional[int], str]:

    texto = str(valor or "").strip()
    if not texto:
        return None, "Informe a duracao do plano em dias."
    if not re.fullmatch(r"\d+", texto):
        return None, f"Duracao invalida: {texto!r}. Use apenas numeros inteiros de dias."
    dias = int(texto)
    if dias < 1:
        return None, "A duracao precisa ser de pelo menos 1 dia."
    if dias > 3650:
        return None, "A duracao nao pode passar de 3650 dias (10 anos)."
    return dias, ""


def _parse_data_lancamento(valor: Any, *, obrigatorio: bool = True) -> tuple[Optional[date], str]:

    texto = str(valor or "").strip()
    if not texto:
        if obrigatorio:
            return None, "Informe uma data valida para o pagamento."
        return None, ""

    data = _parse_date_value(texto)
    if not data:
        return None, f"Data invalida: {texto!r}."

    hoje = _hoje_local()
    limite_passado = hoje.replace(year=hoje.year - LANCAMENTO_ANOS_PASSADO)
    limite_futuro = hoje.replace(year=hoje.year + LANCAMENTO_ANOS_FUTURO)
    if data < limite_passado:
        return None, f"Data muito antiga ({_fmt_date(data.isoformat())}). Confira o ano."
    if data > limite_futuro:
        return None, f"Data muito no futuro ({_fmt_date(data.isoformat())}). Confira o ano."
    return data, ""


def _plan_expiration_rows(alert_days: int = FINANCEIRO_RENEWAL_ALERT_DAYS) -> List[Dict[str, Any]]:
\
\
\
\
\
\
\
\
\
\

    alunos = _students()
    planos = _plans()
    planos_por_aluno = {row["id"]: row["planos"] for row in _student_plan_rows(alunos, planos)}
    hoje = _hoje_local()

    ultimo_por_aluno: Dict[str, Dict[str, Any]] = {}
    for item in _payment_rows():
        aluno_id = str(item.get("aluno_id", ""))
        if aluno_id and aluno_id not in ultimo_por_aluno:
            ultimo_por_aluno[aluno_id] = item

    expiring: List[Dict[str, Any]] = []
    for aluno in alunos:
        aluno_id = str(aluno.get("id", ""))
        item = ultimo_por_aluno.get(aluno_id)
        planos_aluno = planos_por_aluno.get(aluno_id, [])
        if not item or not planos_aluno:
            continue
        vencimento = _parse_date_value(item.get("vencimento_input", ""))
        if not vencimento:
            continue

        days_left = (vencimento - hoje).days
        vencido = days_left < 0
        pago = item.get("status") == "pago"


        if vencido and pago:
            continue
        if not vencido and days_left > alert_days:
            continue

        if vencido:
            dias = abs(days_left)
            status_texto = f"Venceu ha {dias} dia{'s' if dias != 1 else ''}"
        elif days_left == 0:
            status_texto = "Vence hoje"
        else:
            status_texto = f"Vence em {days_left} dia{'s' if days_left != 1 else ''}"

        plano = planos_aluno[0]
        expiring.append(
            {
                "aluno_id": aluno_id,
                "aluno_nome": aluno.get("nome", "Aluno"),
                "email": aluno.get("email", ""),
                "plano_nome": plano.get("nome", "Plano"),
                "plano_valor": _currency(_plan_price(plano)),
                "data_inicio": item.get("data", ""),
                "data_vencimento": _fmt_date(vencimento.isoformat()),
                "dias_restantes": days_left,
                "vencido": vencido,
                "status_pagamento": item.get("status", "pendente"),
                "status_texto": status_texto,
            }
        )
    return sorted(expiring, key=lambda item: item["dias_restantes"])


def _month_label(month_key: str) -> str:
    try:
        parsed = datetime.strptime(month_key, "%Y-%m")
    except (TypeError, ValueError):
        parsed = _agora_local()
    month_names = [
        "Janeiro",
        "Fevereiro",
        "Março",
        "Abril",
        "Maio",
        "Junho",
        "Julho",
        "Agosto",
        "Setembro",
        "Outubro",
        "Novembro",
        "Dezembro",
    ]
    return f"{month_names[parsed.month - 1]} de {parsed.year}"


def _plan_price(plano: Dict[str, Any]) -> float:

    return _to_float(_first(plano, "preco_valor", "preco", "valor", default=0)) or 0.0


def _plan_duration_days(plano: Dict[str, Any], default: int = 30) -> int:
    try:
        return max(1, int(_first(plano, "duracao_dias", default=default) or default))
    except (TypeError, ValueError):
        return default


def _payment_amount(row: Dict[str, Any], student_plans: List[Dict[str, Any]]) -> float:
\
\
\
\
\
\
\
\
\
\
\
\

    tem_coluna_valor = any(chave in row for chave in ("valor", "preco", "valor_pago"))
    amount = _to_float(_first(row, "valor", "preco", "valor_pago", default=0)) or 0.0
    if amount > 0:
        return amount
    if tem_coluna_valor:


        return 0.0
    return _plan_price(student_plans[0]) if student_plans else 0.0


def _payment_date(row: Dict[str, Any]) -> Optional[date]:
    return _parse_date_value(_first(row, "data_recebimento", "data_parcela", "atualizado_em", "created_at", default=""))


def _financeiro_total_received() -> Dict[str, Any]:
    _, rows = _payment_rows_from_table()
    alunos = _students()
    planos = _plans()
    visible_aluno_ids = {str(aluno.get("id", "")) for aluno in alunos}
    planos_por_aluno = {row["id"]: row["planos"] for row in _student_plan_rows(alunos, planos)}

    total = 0.0
    quantidade = 0
    for row in rows:
        status = _payment_status_slug(_first(row, "status_parcela", "status", "status_pagamento", default="pendente"))
        if status != "pago":
            continue
        aluno_id = str(_first(row, "aluno_id", default=""))
        if aluno_id and aluno_id not in visible_aluno_ids:
            continue
        total += _payment_amount(row, planos_por_aluno.get(aluno_id, []))
        quantidade += 1
    return {"total": total, "quantidade": quantidade}


def _financeiro_statement_context(selected_month: str = "", periodo: str = "mensal") -> Dict[str, Any]:
    _, rows = _payment_rows_from_table()
    alunos = _students()
    planos = _plans()
    alunos_por_id = {str(aluno.get("id", "")): aluno for aluno in alunos}
    planos_por_aluno = {row["id"]: row["planos"] for row in _student_plan_rows(alunos, planos)}
    current_month = _hoje_local().strftime("%Y-%m")
    selected_month = selected_month if re.match(r"^\d{4}-\d{2}$", selected_month or "") else current_month
    periodo = periodo if periodo in {"mensal", "trimestral", "semestral", "anual"} else "mensal"
    hoje = _hoje_local()

    statements_by_month: Dict[str, Dict[str, Any]] = {}
    latest_by_student: Dict[str, Dict[str, Any]] = {}
    for row in rows:
        row_date = _payment_date(row)
        if not row_date:
            continue
        month_key = row_date.strftime("%Y-%m")
        aluno_id = str(_first(row, "aluno_id", default=""))
        aluno = alunos_por_id.get(aluno_id, {})


        if not aluno:
            continue
        student_plans = planos_por_aluno.get(aluno_id, [])

        status = _effective_payment_status(row, student_plans, hoje)
        amount = _payment_amount(row, student_plans)


        if aluno_id and aluno_id not in latest_by_student:
            latest_by_student[aluno_id] = {"data": row_date, "status": status}

        statement = statements_by_month.setdefault(
            month_key,
            {
                "mes": month_key,
                "rotulo": _month_label(month_key),
                "total": 0.0,
                "total_pendente": 0.0,
                "quantidade": 0,
                "itens": [],
                "raw_itens": [],
                "counts": {"pago": 0, "pendente": 0, "atrasado": 0},
            },
        )


        if status not in statement["counts"]:
            statement["counts"][status] = 0
        statement["counts"][status] += 1


        statement["raw_itens"].append(
            {
                "aluno_nome": _first(row, "aluno_nome", default=aluno.get("nome", "Aluno")),
                "email": _first(row, "email", default=aluno.get("email", "")),
                "plano_resumo": ", ".join(plan.get("nome", "Plano") for plan in student_plans) or "Sem plano",
                "data": _fmt_date(row_date.isoformat()),
                "data_sort": row_date.isoformat(),
                "valor": _currency(amount),
                "valor_raw": amount,
                "status": status,
            }
        )


        if status == "pago":
            statement["total"] += amount
            statement["quantidade"] += 1
        else:
            statement["total_pendente"] += amount
        statement["itens"].append(
            {
                "aluno_id": aluno_id,
                "aluno_nome": _first(row, "aluno_nome", default=aluno.get("nome", "Aluno")),
                "email": _first(row, "email", default=aluno.get("email", "")),
                "plano_resumo": ", ".join(plan.get("nome", "Plano") for plan in student_plans) or "Sem plano",
                "data": _fmt_date(row_date.isoformat()),
                "data_sort": row_date.isoformat(),
                "valor": _currency(amount),
                "status": status,
            }
        )


    for aluno in alunos:
        aluno_id = str(aluno.get("id", ""))
        student_plans = planos_por_aluno.get(aluno_id, [])
        if not student_plans:
            continue
        plano = student_plans[0]
        if not plano.get("recorrente", True):
            continue


        valor_previsto = _plan_price(plano)
        if valor_previsto <= 0:
            continue
        ancora = latest_by_student.get(aluno_id)
        base_date = ancora["data"] if ancora else hoje
        duracao_dias = _plan_duration_days(plano)
        proxima_data = base_date + timedelta(days=duracao_dias)
        month_key = proxima_data.strftime("%Y-%m")
        if month_key < current_month:
            continue
        statement = statements_by_month.setdefault(
            month_key,
            {
                "mes": month_key,
                "rotulo": _month_label(month_key),
                "total": 0.0,
                "total_pendente": 0.0,
                "quantidade": 0,
                "itens": [],
            },
        )
        ja_tem_lancamento_real = any(str(item.get("aluno_id", "")) == aluno_id for item in statement["itens"])
        if ja_tem_lancamento_real:
            continue
        statement["total_pendente"] += valor_previsto
        statement["itens"].append(
            {
                "aluno_id": aluno_id,
                "aluno_nome": aluno.get("nome", "Aluno"),
                "email": aluno.get("email", ""),
                "plano_resumo": plano.get("nome", "Plano"),
                "data": _fmt_date(proxima_data.isoformat()),
                "data_sort": proxima_data.isoformat(),
                "valor": _currency(valor_previsto),
                "status": "previsto",
            }
        )

    if current_month not in statements_by_month:
        statements_by_month[current_month] = {
            "mes": current_month,
            "rotulo": _month_label(current_month),
            "total": 0.0,
            "total_pendente": 0.0,
            "quantidade": 0,
            "itens": [],
        }


    y, m = map(int, current_month.split("-"))
    for _ in range(12):
        key = f"{y:04d}-{m:02d}"
        if key >= FINANCEIRO_HISTORICO_INICIO and key not in statements_by_month:
            statements_by_month[key] = {
                "mes": key,
                "rotulo": _month_label(key),
                "total": 0.0,
                "total_pendente": 0.0,
                "quantidade": 0,
                "itens": [],
            }
        m -= 1
        if m < 1:
            m = 12
            y -= 1


    if selected_month not in statements_by_month:
        statements_by_month[selected_month] = {
            "mes": selected_month,
            "rotulo": _month_label(selected_month),
            "total": 0.0,
            "total_pendente": 0.0,
            "quantidade": 0,
            "itens": [],
        }

    months = sorted(statements_by_month.values(), key=lambda item: item["mes"], reverse=True)


    if periodo == "mensal":
        selected = statements_by_month.get(selected_month) or statements_by_month[current_month]
        selected["itens"] = sorted(selected["itens"], key=lambda item: item.get("data_sort") or item["data"], reverse=True)
        meses_do_periodo = [selected["mes"]]
        extrato_selecionado = {
            **selected,
            "quantidade_itens": len(selected["itens"]),
            "total_formatado": _currency(selected["total"]),
            "total_pendente_formatado": _currency(selected.get("total_pendente", 0.0)),
        }
    else:

        window = 3 if periodo == "trimestral" else 6 if periodo == "semestral" else 12
        y, m = map(int, selected_month.split("-"))

        window_keys: List[str] = []
        for offset in range(window - 1, -1, -1):
            mm = m - offset
            yy = y
            while mm <= 0:
                mm += 12
                yy -= 1
            window_keys.append(f"{yy:04d}-{mm:02d}")
        meses_do_periodo = list(window_keys)

        total = 0.0
        total_pendente = 0.0
        itens: List[Dict[str, Any]] = []
        for key in window_keys:
            stmt = statements_by_month.get(key, {"total": 0.0, "total_pendente": 0.0, "itens": []})
            total += stmt.get("total", 0.0)
            total_pendente += stmt.get("total_pendente", 0.0)
            itens.extend(stmt.get("itens", []))

        itens = sorted(itens, key=lambda item: item.get("data_sort") or item["data"], reverse=True)
        rotulo = f"{_month_label(window_keys[0])} — {_month_label(window_keys[-1])}"


        quantidade_paga = len([item for item in itens if item.get("status") == "pago"])
        extrato_selecionado = {
            "mes": selected_month,
            "rotulo": rotulo,
            "total": total,
            "total_pendente": total_pendente,
            "quantidade": quantidade_paga,
            "quantidade_itens": len(itens),
            "itens": itens,
            "total_formatado": _currency(total),
            "total_pendente_formatado": _currency(total_pendente),
        }

    return {
        "extrato_mes_atual": statements_by_month[current_month],
        "extrato_selecionado": extrato_selecionado,
        "extratos_meses": [
            {
                **statement,
                "total_formatado": _currency(statement["total"]),
                "total_pendente_formatado": _currency(statement.get("total_pendente", 0.0)),
            }
            for statement in months
        ],
        "mes_extrato": extrato_selecionado.get("mes", selected_month),
        "periodo_extrato": periodo,


        "meses_do_periodo": meses_do_periodo,
    }


def _plan_period_label(duracao_dias: Any) -> str:
\
\
\
\
\
\

    try:
        dias = max(1, int(duracao_dias or 30))
    except (TypeError, ValueError):
        dias = 30
    if dias == 30:
        return "por mes"
    if dias == 7:
        return "por semana"
    if dias == 365:
        return "por ano"
    if dias % 30 == 0:
        meses = dias // 30
        return f"a cada {meses} meses"
    return f"por {dias} dias"


@_request_cache
def _plans() -> List[Dict[str, Any]]:


    rows = _optional_rows(TABLE_PLANOS)
    normalized: List[Dict[str, Any]] = []
    for row in rows:


        if not _plan_visible_to_current_personal(row):
            continue
        duracao = _first(row, "duracao_dias", default=30)
        normalized.append(
            {
                **row,
                "id": row.get("id", ""),
                "nome": _first(row, "nome", default="Plano"),
                "preco": _currency(_first(row, "preco", "valor", default=0)),
                "preco_valor": _first(row, "preco", "valor", default=0),
                "descricao": _first(row, "descricao", default=""),
                "duracao_dias": duracao,
                "periodo": _plan_period_label(duracao),
                "recorrente": bool(_first(row, "recorrente", default=True)),
                "gerenciar_url": url_for("gerenciar_plano", plano_id=row.get("id", "")),
            }
        )
    return normalized


def _plans_for_background_jobs() -> List[Dict[str, Any]]:
    normalized: List[Dict[str, Any]] = []
    for row in _optional_rows(TABLE_PLANOS):
        normalized.append(
            {
                **row,
                "id": row.get("id", ""),
                "nome": _first(row, "nome", default="Plano"),
                "preco": _currency(_first(row, "preco", "valor", default=0)),
                "preco_valor": _first(row, "preco", "valor", default=0),
                "descricao": _first(row, "descricao", default=""),
                "duracao_dias": _first(row, "duracao_dias", default=30),
                "recorrente": bool(_first(row, "recorrente", default=True)),
            }
        )
    return normalized


def _student_plan_rows(alunos: List[Dict[str, Any]], planos: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    planos_por_id = {str(plano.get("id", "")): plano for plano in planos}
    rows: List[Dict[str, Any]] = []
    for aluno in alunos:
        linked_plan_ids: List[str] = []
        raw_values = [
            _first(aluno, "plano_id", default=""),
            aluno.get("plano") if str(aluno.get("plano", "")).strip() in planos_por_id else "",
            _first(aluno, "planos", "planos_ids", "plano_ids", default=[]),
        ]
        for raw_value in raw_values:
            values = raw_value if isinstance(raw_value, list) else [raw_value]
            for value in values:
                plan_id = str(value or "").strip()
                if plan_id and plan_id not in linked_plan_ids:
                    linked_plan_ids.append(plan_id)

        for plano in planos:
            aluno_id = str(_first(plano, "aluno_id", default="")).strip()
            if aluno_id and aluno_id == str(aluno.get("id", "")) and str(plano.get("id", "")) not in linked_plan_ids:
                linked_plan_ids.append(str(plano.get("id", "")))

        linked_plans: List[Dict[str, Any]] = []
        for plan_id in linked_plan_ids:
            plano_ref = planos_por_id.get(plan_id)
            if plano_ref:
                linked_plans.append(plano_ref)
            elif plan_id and plan_id.lower() not in {"nao definido", "não definido"}:
                linked_plans.append({"id": plan_id, "nome": plan_id, "preco": "", "periodo": ""})

        rows.append(
            {
                "id": aluno.get("id", ""),
                "nome": aluno.get("nome", "Aluno"),
                "email": aluno.get("email", ""),
                "planos": linked_plans,
                "total_planos": len(linked_plans),
            }
        )
    return rows


def _plan_visible_to_current_personal(plano: Dict[str, Any]) -> bool:
\
\
\
\
\
\
\
\
\
\
\
\
\

    if not _row_owner_value(plano):
        return True
    return _owner_visible_to_current_personal(plano)


def _owned_plan_or_none(plano_id: str) -> Optional[Dict[str, Any]]:
\
\
\
\
\
\
\
\
\
\
\

    resultado = _select_one(TABLE_PLANOS, plano_id)
    if not resultado["ok"] or not resultado["data"]:
        return None
    plano = resultado["data"]
    if not _plan_visible_to_current_personal(plano):
        return None
    return plano


def _db_plan_options() -> List[Dict[str, Any]]:
    return [plan for plan in _plans() if _is_uuid(plan.get("id"))]


def _resolve_plan_id(value: Any) -> Optional[str]:
    text = str(value or "").strip()
    if not text:
        return None
    if _is_uuid(text):
        return text
    wanted = _slug_text(text)
    for plan in _db_plan_options():
        if wanted in {_slug_text(plan.get("id")), _slug_text(plan.get("nome"))}:
            return str(plan["id"])
    return None


def _landing_resources() -> List[Dict[str, Any]]:
    return [
        {"icone": "AL", "titulo": "Gestao de alunos", "descricao": "Cadastre, acompanhe e gerencie todos os seus alunos em um unico lugar."},
        {"icone": "TR", "titulo": "Treinos personalizados", "descricao": "Crie planilhas de treino sob medida com banco de exercicios e organizacao centralizada."},
        {"icone": "AG", "titulo": "Agenda inteligente", "descricao": "Gerencie horarios, sessoes e compromissos com uma rotina mais clara."},
        {"icone": "EV", "titulo": "Acompanhamento", "descricao": "Acompanhe evolucao, avaliacoes e progresso de cada aluno em um unico painel."},
    ]


def _landing_plans() -> List[Dict[str, Any]]:

    chave = str(session.get("user_email") or "")
    agora = time.monotonic()
    guardado = _landing_plans_cache.get(chave)
    if guardado and agora - guardado[0] < _LANDING_PLANS_TTL_SECONDS:
        return copy.deepcopy(guardado[1])
    planos = _landing_plans_uncached()
    _landing_plans_cache[chave] = (agora, copy.deepcopy(planos))
    return planos


def _landing_plans_uncached() -> List[Dict[str, Any]]:
    db_plans = _plans()
    if len(db_plans) >= 3:
        return db_plans[:3]
    return [
        {"nome": "Starter", "preco": "R$ 49", "periodo": "/mes", "beneficios": ["Ate 10 alunos", "Treinos ilimitados", "Agenda basica"], "popular": False, "url": url_for("cadastro")},
        {"nome": "Pro", "preco": "R$ 99", "periodo": "/mes", "beneficios": ["Alunos ilimitados", "Google Calendar", "Relatorios financeiros", "Mensagens ilimitadas"], "popular": True, "url": url_for("cadastro")},
        {"nome": "Enterprise", "preco": "R$ 199", "periodo": "/mes", "beneficios": ["Tudo do Pro", "Multiplos personais", "API personalizada", "Suporte prioritario"], "popular": False, "url": url_for("cadastro")},
    ]


@app.get("/health")
def health():
    return {"ok": True, "supabase": _ready()}


def _migrar_pastas_drive_para_id(service: Any, alunos: List[Dict[str, Any]]) -> Dict[str, Any]:
\
\
\
\
\
\
\
\
\
\

    root_id = _drive_root_folder_id(service)
    grupos = ["ON LINE", "INATIVOS", "ATIVOS"]
    resultados: List[Dict[str, Any]] = []

    for aluno in alunos:
        aluno_id = str(_first(aluno, "id", default=""))
        nome = _first(aluno, "nome", default="")
        if not aluno_id:
            continue


        id_folder = _drive_get_or_create_folder(service, aluno_id, root_id)
        arquivos_movidos = 0
        erros: List[str] = []

        for grupo in grupos:
            grupo_folder = _drive_find_folder(service, grupo, root_id)
            if not grupo_folder:
                continue


            aluno_folder_antigo = _drive_find_folder_fuzzy(service, nome, grupo_folder)
            if not aluno_folder_antigo:
                continue
            try:
                resp = service.files().list(
                    q=f"'{_drive_query_text(aluno_folder_antigo)}' in parents and trashed = false",
                    spaces="drive",
                    fields="files(id, name)",
                    pageSize=100,
                    supportsAllDrives=True,
                    includeItemsFromAllDrives=True,
                ).execute()
                for f in resp.get("files", []):
                    service.files().update(
                        fileId=f["id"],
                        addParents=id_folder,
                        removeParents=aluno_folder_antigo,
                        fields="id, parents",
                        supportsAllDrives=True,
                    ).execute()
                    arquivos_movidos += 1
            except Exception as exc:
                erros.append(f"{grupo}: {exc}")

        resultados.append({
            "aluno": nome,
            "id": aluno_id,
            "arquivos_movidos": arquivos_movidos,
            "erros": erros,
        })

    return {"ok": True, "resultados": resultados}


def _arquivo_meta_file(aluno_id: str) -> Path:
    return UPLOADS_DIR_ANAMNESES / str(aluno_id) / ".meta.json"


def _load_arquivos_meta(aluno_id: str) -> List[Dict[str, Any]]:
    meta_file = _arquivo_meta_file(aluno_id)
    if not meta_file.exists():
        return []
    try:
        data = json.loads(meta_file.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception as exc:
        app.logger.warning("Nao foi possivel carregar metadados de arquivos do aluno: %s", exc)
        return []


def _save_arquivos_meta(aluno_id: str, arquivos: List[Dict[str, Any]]) -> None:
    pasta = UPLOADS_DIR_ANAMNESES / str(aluno_id)
    pasta.mkdir(parents=True, exist_ok=True)
    _arquivo_meta_file(aluno_id).write_text(
        json.dumps(arquivos, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def _arquivos_context(aluno_id: str) -> Dict[str, Any]:
    arquivos = _load_arquivos_meta(aluno_id) if aluno_id else []
    for arq in arquivos:
        arq["download_url"] = (
            url_for("baixar_arquivo_anamnese", aluno_id=aluno_id, file_id=arq["id"])
            if aluno_id and arq.get("id")
            else "#"
        )
        arq["is_folder"] = False
        arq["download_label"] = "Baixar"
    return {
        "files": arquivos,
        "ready": True,
        "can_upload": True,
        "upload_url": url_for("upload_arquivo_anamnese", aluno_id=aluno_id) if aluno_id else "",
    }


@app.get("/service-worker.js")
def pwa_service_worker():
    return send_file(STATIC_DIR / "service-worker.js", mimetype="text/javascript", max_age=0)


@app.route("/")
@app.route("/index.html")
def index():


    site = _load_landing_config()
    return render_template(
        "index.html",
        site=site,
        apresentacao_paragrafos=_paragrafos_do_texto(site["apresentacao_texto"]),
        recursos=_landing_resources(),
        planos=_landing_plans(),
        badge_popular="Popular",
        **_common_brand_context(),
    )


@app.route("/cadastro", methods=["GET", "POST"])
@app.route("/Cadastro.html", methods=["GET", "POST"])
def cadastro():
    if DEV_BYPASS_AUTH:
        flash("Modo teste ativo: cadastro e login foram desativados temporariamente para facilitar a validacao das telas.", "info")
        return redirect(url_for("dashboard"))
    if request.method == "POST":
        csrf_error = _require_csrf()
        if csrf_error:
            flash(csrf_error, "error")
            return render_template("Cadastro.html", **_common_brand_context())

        nome = request.form.get("nome", "").strip()
        email = request.form.get("email", "").strip().lower()
        senha = request.form.get("senha", "").strip()
        tipo_conta = request.form.get("tipo-conta", "Personal Trainer").strip()
        nascimento = request.form.get("nascimento", "").strip()
        confirmar = request.form.get("confirmar-senha", "").strip()

        if not nome or not email or not senha:
            flash("Preencha nome, email e senha.", "error")
        elif senha != confirmar:
            flash("As senhas nao conferem.", "error")
        elif not _ready():
            flash("Supabase nao configurado neste computador.", "error")
        elif not _table_has_local_passwords():
            flash(_local_auth_schema_message(), "error")
        else:
            existing = _find_user_by_email(email)
            if existing["ok"] and existing["data"]:
                flash("Ja existe uma conta com esse email.", "error")
            else:
                payload = {
                    "nome": nome,
                    "email": email,
                    "senha_hash": generate_password_hash(senha),
                    "tipo_conta": tipo_conta,
                    "nascimento": nascimento,
                }
                _apply_signup_approval_fields(payload)
                created = _insert(TABLE_USUARIOS, payload)
                if created["ok"]:
                    row = created["data"][0] if isinstance(created.get("data"), list) and created["data"] else payload
                    if _requires_personal_approval(tipo_conta):
                        session["cadastro_analise_email"] = email
                        session["cadastro_analise_nome"] = nome
                        return redirect(url_for("cadastro_analise"))
                    _send_welcome_email(row)
                    flash("Cadastro realizado com sucesso. Agora voce ja pode entrar.", "success")
                    return redirect(url_for("login"))
                flash(_auth_write_error_message(created["error"]), "error")

    return render_template("Cadastro.html", **_common_brand_context())


@app.get("/cadastro/analise")
def cadastro_analise():
    return render_template(
        "cadastro_analise.html",
        candidato_nome=session.pop("cadastro_analise_nome", ""),
        candidato_email=session.pop("cadastro_analise_email", ""),
        **_common_brand_context(),
    )


@app.route("/login", methods=["GET", "POST"])
@app.route("/login.html", methods=["GET", "POST"])
@app.route("/Login.html", methods=["GET", "POST"])
@_login_rate_limit
def login():
    if DEV_BYPASS_AUTH:
        flash("Modo teste ativo: voce entrou automaticamente sem precisar fazer login.", "info")
        return redirect(url_for("dashboard"))
    next_url = _safe_next_url(request.values.get("next", ""), "")
    if request.method == "POST":
        csrf_error = _require_csrf()
        if csrf_error:
            flash(csrf_error, "error")
            return render_template("Login.html", **_login_context(next_url))

        email = request.form.get("email", "").strip().lower()
        senha = request.form.get("senha", "").strip()
        if not email or not senha:
            flash("Informe email e senha.", "error")
            return render_template("Login.html", **_login_context(next_url))

        user_data: Optional[Dict[str, Any]] = None

        if not _table_has_local_passwords():
            flash(_local_auth_schema_message(), "error")
            return render_template("Login.html", **_login_context(next_url))

        result = _find_user_by_email(email)
        row = result["data"] if result["ok"] else None
        if not row:
            flash("Email ou senha invalidos.", "error")
            return render_template("Login.html", **_login_context(next_url))

        senha_hash = row.get("senha_hash")
        if not senha_hash:
            flash("Este usuario ainda nao possui senha cadastrada. Crie uma nova conta ou atualize a coluna senha_hash.", "error")
            return render_template("Login.html", **_login_context(next_url))

        if not check_password_hash(str(senha_hash), senha):
            flash("Email ou senha invalidos.", "error")
            return render_template("Login.html", **_login_context(next_url))

        user_data = row

        if not user_data:
            flash("Nao foi possivel localizar o perfil desse usuario.", "error")
            return render_template("Login.html", **_login_context(next_url))

        if not _can_access_personal_area(user_data):
            flash(_personal_access_message(user_data), "error")
            return render_template("Login.html", **_login_context(next_url))


        if _normalize_user_text(_first(user_data, "tipo_conta", default="")) == "aluno":
            aluno_row = _aluno_row_by_email(email)
            if aluno_row and _as_bool(_first(aluno_row, "acesso_bloqueado", default=False)):
                flash("Seu acesso esta suspenso no momento. Fale com seu personal para liberar novamente.", "error")
                return render_template("Login.html", **_login_context(next_url))


        session.permanent = True
        user_payload = _session_payload_from_user_row(user_data, {"email": email, "nome": email.split("@")[0], "sub": ""})
        _set_session_user(user_payload)
        role = str(user_payload["tipo_conta"]).strip().lower()
        return redirect(_clean_auth_next_url(next_url, _auth_default_url(role)))

    return render_template("Login.html", **_login_context(next_url))


@app.route("/recuperar-senha", methods=["GET", "POST"])
def recuperar_senha():
    if request.method == "POST":
        csrf_error = _require_csrf()
        if csrf_error:
            flash(csrf_error, "error")
            return render_template("recuperar_senha.html", modo="solicitar", **_common_brand_context())

        email = request.form.get("email", "").strip().lower()
        if email and _ready():
            result = _find_user_by_email(email)
            user = result["data"] if result["ok"] else None
            if user:
                token = URLSafeTimedSerializer(app.config["SECRET_KEY"]).dumps(email, salt="password-reset")
                _send_password_reset_email(user, token)
        flash("Se o email estiver cadastrado, enviaremos as instrucoes de recuperacao.", "success")
        return redirect(url_for("login"))

    return render_template("recuperar_senha.html", modo="solicitar", **_common_brand_context())


@app.route("/redefinir-senha/<token>", methods=["GET", "POST"])
def redefinir_senha(token: str):
    try:
        email = URLSafeTimedSerializer(app.config["SECRET_KEY"]).loads(
            token,
            salt="password-reset",
            max_age=PASSWORD_RESET_MAX_AGE_SECONDS,
        )
    except SignatureExpired:
        flash("O link de recuperacao expirou. Solicite um novo.", "error")
        return redirect(url_for("recuperar_senha"))
    except BadSignature:
        flash("Link de recuperacao invalido.", "error")
        return redirect(url_for("recuperar_senha"))

    result = _find_user_by_email(str(email).strip().lower())
    user = result["data"] if result["ok"] else None
    if not user:
        flash("Nao foi possivel localizar a conta para redefinir a senha.", "error")
        return redirect(url_for("recuperar_senha"))

    if request.method == "POST":
        csrf_error = _require_csrf()
        if csrf_error:
            flash(csrf_error, "error")
            return render_template("recuperar_senha.html", modo="redefinir", token=token, **_common_brand_context())
        senha = request.form.get("senha", "").strip()
        confirmar = request.form.get("confirmar-senha", "").strip()
        if not senha:
            flash("Informe a nova senha.", "error")
        elif senha != confirmar:
            flash("As senhas nao conferem.", "error")
        else:
            updated = _update(TABLE_USUARIOS, str(user.get("id")), {"senha_hash": generate_password_hash(senha)})
            if updated["ok"]:
                flash("Senha atualizada com sucesso. Voce ja pode entrar.", "success")
                return redirect(url_for("login"))
            flash(updated["error"] or "Nao foi possivel atualizar a senha.", "error")

    return render_template("recuperar_senha.html", modo="redefinir", token=token, **_common_brand_context())


@app.route("/logout", methods=["GET", "POST"])
def logout():
    _clear_session()
    flash("Sessao encerrada.", "success")
    return redirect("/index.html")


@app.get("/abrir-como-desenvolvedor")
def abrir_como_desenvolvedor():
    if not DEV_BYPASS_AUTH:
        flash("O modo desenvolvedor esta desativado neste ambiente.", "error")
        return redirect(url_for("login"))
    perfil = (request.args.get("perfil", "personal") or "personal").strip().lower()
    destino = "/aluno/dashboard" if perfil == "aluno" else "/dashboard"
    _set_session_user(_dev_user_for_path(destino))
    flash("Modo desenvolvedor ativo. Login liberado temporariamente para teste das telas.", "info")
    return redirect(url_for("aluno_dashboard" if perfil == "aluno" else "dashboard"))


def _start_google_oauth(mode: str, next_url: str):
    safe_next = _safe_next_url(next_url, "")
    if not _google_calendar_enabled():
        flash("Login com Google nao configurado neste ambiente.", "error")
        return redirect(url_for("login", next=safe_next) if safe_next else url_for("login"))


    scopes = GOOGLE_LOGIN_SCOPES if mode == "login" else GOOGLE_SCOPES
    flow = _google_oauth_flow(scopes=scopes)
    authorization_options = {
        "access_type": "offline",
        "include_granted_scopes": "true",
    }
    if mode == "connect":
        authorization_options["prompt"] = "consent"
    else:
        authorization_options["prompt"] = "select_account"
    authorization_url, state = flow.authorization_url(**authorization_options)


    session.permanent = True
    session["google_oauth_state"] = state
    session["google_oauth_next"] = safe_next
    session["google_oauth_mode"] = mode
    session["google_oauth_scopes"] = scopes


    _store_oauth_state(state, mode, safe_next, scopes)
    return redirect(authorization_url)


@app.get("/login/google")
def google_login():
    if DEV_BYPASS_AUTH:
        flash("Modo teste ativo: voce entrou automaticamente sem precisar fazer login.", "info")
        return redirect(url_for("dashboard"))
    return _start_google_oauth("login", request.args.get("next", ""))


@app.get("/cadastro/google")
def google_signup():
    if DEV_BYPASS_AUTH:
        flash("Modo teste ativo: cadastro desativado temporariamente.", "info")
        return redirect(url_for("dashboard"))
    return _start_google_oauth("signup", request.args.get("next", ""))


@app.route("/cadastro/google/completar", methods=["GET", "POST"])
def google_signup_completar():
    if DEV_BYPASS_AUTH:
        flash("Modo teste ativo: cadastro desativado temporariamente.", "info")
        return redirect(url_for("dashboard"))

    google_user = session.get("google_signup_user")
    if not google_user:
        flash("Sessao de cadastro expirada. Inicie o cadastro novamente.", "error")
        return redirect(url_for("cadastro"))

    if request.method == "POST":
        csrf_error = _require_csrf()
        if csrf_error:
            flash(csrf_error, "error")
            return render_template("cadastro_google_completar.html", google_user=google_user, **_common_brand_context())

        nome = request.form.get("nome", "").strip()
        email = str(google_user.get("email", "")).strip().lower()
        nascimento = request.form.get("nascimento", "").strip()
        senha = request.form.get("senha", "").strip()
        confirmar = request.form.get("confirmar-senha", "").strip()
        tipo_conta = request.form.get("tipo-conta", "Personal Trainer").strip()

        if not nome:
            flash("Preencha o nome completo.", "error")
        elif senha and senha != confirmar:
            flash("As senhas nao conferem.", "error")
        elif not _ready():
            flash("Supabase nao configurado neste computador.", "error")
        else:
            existing = _find_user_by_email(email)
            if existing["ok"] and existing["data"]:
                flash("Ja existe uma conta com esse email Google. Faca login.", "error")
                session.pop("google_signup_user", None)
                return redirect(url_for("login"))

            payload: Dict[str, Any] = {
                "nome": nome,
                "email": email,
                "tipo_conta": tipo_conta,
                "nascimento": nascimento,
            }
            auth_user_id = _auth_user_id_para_banco(google_user.get("sub"))
            if auth_user_id:
                payload["auth_user_id"] = auth_user_id
            _apply_signup_approval_fields(payload)
            if senha and _table_has_local_passwords():
                payload["senha_hash"] = generate_password_hash(senha)

            created = _insert(TABLE_USUARIOS, payload)
            if created["ok"]:
                session.pop("google_signup_user", None)
                row = created["data"][0] if isinstance(created.get("data"), list) and created["data"] else payload
                if _requires_personal_approval(tipo_conta):
                    session["cadastro_analise_email"] = email
                    session["cadastro_analise_nome"] = nome
                    return redirect(url_for("cadastro_analise"))
                _send_welcome_email(row)
                user_payload = _session_payload_from_user_row(row, google_user)
                _set_session_user(user_payload)
                flash("Cadastro realizado com sucesso. Bem-vindo!", "success")
                role = str(user_payload["tipo_conta"]).strip().lower()
                return redirect(url_for("aluno_dashboard" if role == "aluno" else "dashboard"))
            flash(_auth_write_error_message(created.get("error")), "error")

        return render_template("cadastro_google_completar.html", google_user=google_user, **_common_brand_context())

    return render_template("cadastro_google_completar.html", google_user=google_user, **_common_brand_context())


@app.get("/google-calendar/connect")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def google_calendar_connect():
    return_url = _google_connect_return_url(url_for("dashboard"))
    if not _google_calendar_enabled():
        flash("Google nao configurado neste ambiente.", "error")
        return redirect(return_url)
    return _start_google_oauth("connect", return_url)


@app.get("/google-calendar/callback")
def google_calendar_callback():
    state = session.get("google_oauth_state")
    mode = session.get("google_oauth_mode")
    stored_next = session.get("google_oauth_next")
    stored_scopes = session.get("google_oauth_scopes")


    if not state:
        returned_state = request.args.get("state", "")
        record = _load_oauth_state(returned_state)
        if record:
            state = returned_state
            mode = mode or record.get("mode")
            stored_next = stored_next or record.get("next")
            stored_scopes = stored_scopes or record.get("scopes")

    mode = mode or "connect"
    return_url = _clean_auth_next_url(
        stored_next or "",
        url_for("login" if mode == "login" else "dashboard"),
    )
    if not _google_calendar_enabled():
        flash("Google nao configurado neste ambiente.", "error")
        return redirect(return_url)
    if not state:
        flash("A autorizacao do Google expirou. Tente conectar novamente.", "error")
        return redirect(return_url)
    try:
        flow = _google_oauth_flow(state=state, scopes=stored_scopes)


        authorization_response = request.url
        if GOOGLE_REDIRECT_URI.startswith("https://") and authorization_response.startswith("http://"):
            authorization_response = "https://" + authorization_response[len("http://"):]
        flow.fetch_token(authorization_response=authorization_response)
        credentials = flow.credentials
        session.pop("google_oauth_state", None)
        session.pop("google_oauth_mode", None)
        session.pop("google_oauth_scopes", None)
        _discard_oauth_state(state)
        requested_next = session.pop("google_oauth_next", None) or stored_next or return_url
        session.pop("remember_login", None)

        if mode == "signup":
            google_user = _google_user_info_from_credentials(credentials)
            email = google_user.get("email", "")
            existing_user = _find_user_by_email(email)
            if existing_user["ok"] and existing_user["data"]:
                flash("Ja existe uma conta com esse email Google. Faca login.", "error")
                return redirect(url_for("login"))
            existing_student = _select_first_by(TABLE_ALUNOS, "email", email)
            if existing_student["ok"] and existing_student["data"]:
                flash("Este email ja esta cadastrado como aluno. Faca login.", "error")
                return redirect(url_for("login"))
            _save_google_credentials(email, credentials)
            session["google_signup_user"] = google_user
            return redirect(url_for("google_signup_completar"))

        if mode == "login":
            google_user = _google_user_info_from_credentials(credentials)
            login_result = _google_login_session_payload(google_user)
            if not login_result["ok"]:
                flash(login_result["error"], "error")
                return redirect(url_for("login"))
            user_payload = login_result["user"]


            session.permanent = True
            _set_session_user(user_payload)
            email = user_payload.get("email", "")


            if _google_credentials_have_drive_scope(credentials):
                _save_google_credentials(email, credentials)
            role = str(user_payload["tipo_conta"]).strip().lower()
            default_next = _auth_default_url(role)

            safe_next = _clean_auth_next_url(requested_next, default_next)


            if role in GOOGLE_SERVICE_ROLES and not _has_google_services_token(email):
                flash("Login realizado. Autorize o Google Agenda e Drive para concluir.", "info")
                return redirect(url_for("google_calendar_connect", next=safe_next))
            flash("Login com Google realizado com sucesso.", "success")
            return redirect(safe_next)

        current = _session_user()
        if not current.get("email"):
            flash("Entre com sua conta Google para continuar.", "error")
            return redirect(url_for("login"))
        _save_google_credentials(current.get("email", ""), credentials)
        flash("Google conectado com sucesso.", "success")
        return redirect(_clean_auth_next_url(requested_next, url_for("dashboard")))
    except Exception as exc:
        app.logger.exception("Erro ao concluir OAuth do Google")
        session.pop("google_oauth_state", None)
        session.pop("google_oauth_mode", None)
        session.pop("google_oauth_next", None)
        session.pop("google_oauth_scopes", None)
        _discard_oauth_state(state)
        flash(f"Nao foi possivel concluir a conexao com o Google: {exc}", "error")
    return redirect(return_url)


@app.post("/google-calendar/disconnect")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def google_calendar_disconnect():
    csrf_error = _require_csrf()
    if csrf_error:
        flash(csrf_error, "error")
        return redirect(url_for("agenda"))
    _delete_google_credentials(_session_user().get("email", ""))
    session.pop("google_oauth_state", None)
    session.pop("google_oauth_mode", None)
    flash("Google desconectado.", "success")
    return redirect(url_for("agenda"))


@app.get("/dashboard")
@app.get("/dashboard.html")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def dashboard():
    alunos = _students()
    treinos_lista = _trainings()
    agenda_lista = _schedule_rows()
    avaliacoes_lista = _assessments()
    aulas_concluidas = [item for item in agenda_lista if item["status_classe"] == "concluido"]
    alunos_ids = {str(item.get("id")) for item in alunos}
    treinos_concluidos_app = [
        row
        for row in _load_rows(TABLE_EXECUCOES, filters={"status": "concluido"})
        if str(_first(row, "aluno_id", default="")) in alunos_ids and _e_conclusao_de_treino(row)
    ]
    return render_template(
        "dashboard.html",
        total_alunos=len(alunos),
        alunos_descricao="Alunos cadastrados",
        total_sessoes=len(aulas_concluidas),
        sessoes_descricao="Aula agendada concluida",

        total_checkins=len(treinos_concluidos_app),
        checkins_descricao="Treino concluido pelo aluno",
        variacao_checkins="",
        adicionar_aluno_destino=url_for("alunos") + "#novo-aluno",
        adicionar_aluno_url=url_for("alunos") + "#novo-aluno",
        criar_treino_url=url_for("treinos") + "#novo-treino-modal",
        agendar_aula_url=url_for("agenda") + "#nova-aula",
        total_avaliacoes=len(avaliacoes_lista),
        **_personal_context("dashboard"),
    )


@app.route("/conta/redefinir-senha", methods=["GET", "POST"])
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def redefinir_senha_admin():

    contexto = {**_common_brand_context(), "voltar_url": url_for("alunos")}
    if request.method == "POST":
        csrf_error = _require_csrf()
        if csrf_error:
            flash(csrf_error, "error")
            return render_template("redefinir_senha_admin.html", **contexto)
        email = request.form.get("email", "").strip().lower()
        nova = request.form.get("nova_senha", "").strip()
        confirmar = request.form.get("confirmar_senha", "").strip()
        if not email or not nova:
            flash("Informe o e-mail e a nova senha.", "error")
        elif len(nova) < 6:
            flash("A nova senha precisa ter pelo menos 6 caracteres.", "error")
        elif nova != confirmar:
            flash("As senhas nao conferem.", "error")
        elif not _table_has_local_passwords():
            flash(_local_auth_schema_message(), "error")
        else:
            existe = _find_user_by_email(email)
            if not (existe["ok"] and existe["data"]):
                flash(f"Nenhum usuario com o e-mail {email} foi encontrado.", "error")
            else:
                result = _set_user_password_by_email(email, generate_password_hash(nova))
                if result["ok"]:
                    flash(f"Senha redefinida com sucesso para {email}.", "success")
                else:
                    flash(_auth_write_error_message(result.get("error")), "error")
        return render_template("redefinir_senha_admin.html", **contexto)
    return render_template("redefinir_senha_admin.html", **contexto)


def _gravar_aluno(gravar, payload: Dict[str, Any]) -> Dict[str, Any]:
\
\
\
\
\

    resultado = gravar(payload)
    if not resultado["ok"] and "sexo" in payload and _missing_column_error(resultado["error"], "sexo"):
        resultado = gravar({chave: valor for chave, valor in payload.items() if chave != "sexo"})
        if resultado["ok"]:
            flash("Aluno salvo, mas o sexo nao foi gravado: falta rodar supabase_migration_aluno_sexo.sql no banco.", "error")
    return resultado


@app.route("/alunos", methods=["GET", "POST"])
@app.route("/alunos.html", methods=["GET", "POST"])
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def alunos():
    if request.method == "POST":
        csrf_error = _require_csrf()
        if csrf_error:
            flash(csrf_error, "error")
            return redirect(url_for("alunos"))
        nome = request.form.get("nome", "").strip()
        email = request.form.get("email", "").strip().lower()
        senha_inicial = request.form.get("senha", "").strip()
        criar_login = request.form.get("criar_login") == "1"
        enviar_email = request.form.get("enviar_email") == "1"


        precisa_login = criar_login or enviar_email
        status_aluno = _slug_status(request.form.get("status") or "ativo")
        if status_aluno not in {"ativo", "inativo", "online"}:
            status_aluno = "ativo"
        if precisa_login and not email:
            flash("Para criar o login e enviar o acesso, informe um email.", "error")
            return redirect(url_for("alunos") + "#novo-aluno")
        if precisa_login:
            existing = _find_user_by_email(email)
            if existing["ok"] and existing["data"]:
                flash("Ja existe um usuario com esse email. Use outro email para criar o login do aluno.", "error")
                return redirect(url_for("alunos") + "#novo-aluno")
        plano_id = _resolve_plan_id(request.form.get("plano"))
        payload = {
            "nome": nome,
            "email": email,
            "telefone": request.form.get("telefone"),
            "objetivo": request.form.get("objetivo"),
            "data_nascimento": request.form.get("data_nascimento") or request.form.get("nascimento"),
            "sexo": _sexo_normalizado(request.form.get("sexo")),
            "experiencias_anteriores": request.form.get("experiencias_anteriores"),
            "restricoes_fisicas": request.form.get("restricoes_fisicas"),
            "status": status_aluno,
            "plano": plano_id,
            STUDENT_OWNER_FIELD: _current_personal_id(),
        }
        result = _gravar_aluno(lambda dados: _insert(TABLE_ALUNOS, dados), payload)
        if not result["ok"]:
            flash(result["error"] or "Nao foi possivel criar o aluno.", "error")
            return redirect(url_for("alunos"))
        if precisa_login:
            login_password = senha_inicial or SENHA_INICIAL_PADRAO
            user_payload = {
                "nome": nome,
                "email": email,
                "tipo_conta": "Aluno",
                "nascimento": request.form.get("data_nascimento") or request.form.get("nascimento"),
                "senha_hash": generate_password_hash(login_password),
            }
            user_result = _insert(TABLE_USUARIOS, user_payload)
            if not user_result["ok"]:
                flash(
                    "Aluno criado, mas nao foi possivel criar o login. "
                    + (user_result["error"] or "Verifique a tabela de usuarios."),
                    "error",
                )
                return redirect(url_for("alunos"))
            user_row = user_result["data"][0] if isinstance(user_result.get("data"), list) and user_result["data"] else user_payload
            _send_welcome_email(user_row)
            if senha_inicial:
                flash("Aluno criado com sucesso e login liberado.", "success")
            else:
                flash(f"Aluno criado com sucesso. Como a senha ficou em branco, o login inicial foi definido como {SENHA_INICIAL_PADRAO}.", "success")
            if enviar_email:
                envio = _send_login_email(nome, email, login_password)
                if envio["ok"]:
                    flash(f"Dados de acesso enviados por e-mail para {email}.", "success")
                else:
                    flash(f"Login criado, mas o e-mail nao foi enviado: {envio['error']}", "error")
            return redirect(url_for("alunos"))
        flash("Aluno criado com sucesso.", "success")
        return redirect(url_for("alunos"))

    search = request.args.get("busca", "").strip().lower()
    status_filter = request.args.get("status", "").strip().lower()
    aluno_edicao_id = request.args.get("editar_aluno_id", "")
    arquivos_aluno_id = request.args.get("arquivos_aluno_id", "")
    alunos_lista = _students()
    total_ativos = sum(1 for a in alunos_lista if _slug_status(a.get("status", "ativo")) == "ativo")
    total_online = sum(1 for a in alunos_lista if _slug_status(a.get("status", "ativo")) == "online")
    total_inativos = sum(1 for a in alunos_lista if _slug_status(a.get("status", "ativo")) == "inativo")
    if search:
        alunos_lista = [aluno for aluno in alunos_lista if search in (aluno.get("nome") or "").lower() or search in (aluno.get("email") or "").lower()]
    if status_filter in {"ativo", "inativo", "online"}:
        alunos_lista = [aluno for aluno in alunos_lista if _slug_status(aluno.get("status", "ativo")) == status_filter]
    aluno_edicao = next((aluno for aluno in alunos_lista if aluno["id"] == aluno_edicao_id), {})
    form = {}
    if aluno_edicao:
        form = {
            **aluno_edicao,
            "plano": aluno_edicao.get("plano_id", ""),
            "status": _slug_status(aluno_edicao.get("status", "ativo")) if _slug_status(aluno_edicao.get("status", "ativo")) in {"ativo", "inativo", "online"} else "ativo",
        }
    arquivos_aluno = next((aluno for aluno in alunos_lista if aluno["id"] == arquivos_aluno_id), {})
    arquivos_drive = _google_drive_context(arquivos_aluno) if arquivos_aluno else {}

    for aluno in alunos_lista:
        aluno["tem_whatsapp"] = bool(wa.normalizar_numero(aluno.get("telefone")))


    wa_login = session.pop("wa_login_resultado", None)
    return render_template(
        "alunos.html",
        alunos=alunos_lista,
        wa_login=wa_login,
        senha_padrao=SENHA_INICIAL_PADRAO,
        aluno_edicao=aluno_edicao,
        arquivos_aluno=arquivos_aluno,
        arquivos_drive=arquivos_drive,
        form=form,
        busca=search,
        filtros={"busca": search, "status": status_filter},
        total_alunos=len(alunos_lista),
        total_ativos=total_ativos,
        total_online=total_online,
        total_inativos=total_inativos,
        planos=_db_plan_options(),
        criar_aluno_url=url_for("alunos"),
        excluir_aluno_base_url="/alunos",
        editar_aluno_base_url="/alunos",
        detalhes_aluno_base_url="/alunos",
        csrf_form_token=_csrf_token,
        **_personal_context("alunos"),
    )


@app.get("/alunos/novo")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def novo_aluno_redirect():
    return redirect(url_for("alunos") + "#novo-aluno")


@app.get("/alunos/<aluno_id>")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def aluno_perfil(aluno_id: str):
    return redirect(url_for("avaliacoes", aluno_id=aluno_id))


@app.route("/alunos/<aluno_id>/editar", methods=["GET", "POST"])
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def editar_aluno(aluno_id: str):
    aluno_row = _owned_student_or_none(aluno_id)
    if not aluno_row:
        flash("Aluno nao encontrado.", "error")
        return redirect(url_for("alunos"))

    if request.method == "POST":
        csrf_error = _require_csrf()
        if csrf_error:
            flash(csrf_error, "error")
            return redirect(url_for("editar_aluno", aluno_id=aluno_id))
        status_aluno = _slug_status(request.form.get("status") or "ativo")
        if status_aluno not in {"ativo", "inativo", "online"}:
            status_aluno = "ativo"
        payload = {
            "nome": request.form.get("nome"),
            "email": request.form.get("email"),
            "telefone": request.form.get("telefone"),
            "objetivo": request.form.get("objetivo"),
            "data_nascimento": request.form.get("data_nascimento"),
            "sexo": _sexo_normalizado(request.form.get("sexo")),
            "status": status_aluno,
            "plano": _resolve_plan_id(request.form.get("plano")),
        }
        result = _gravar_aluno(lambda dados: _update(TABLE_ALUNOS, aluno_id, dados), payload)
        if result["ok"]:
            status_anterior = _slug_status(aluno_row.get("status", "ativo"))
            if status_anterior != status_aluno:
                _aplicar_movimentacao_drive(aluno_id, status_aluno)
            flash("Aluno atualizado com sucesso.", "success")
        else:
            flash(result["error"] or "Nao foi possivel atualizar o aluno.", "error")
        return redirect(url_for("alunos"))

    return redirect(url_for("alunos", editar_aluno_id=aluno_id) + "#novo-aluno")


def _delete_student_children(aluno_id: str) -> None:
\
\
\
\
\
\

    for table in (
        TABLE_EXECUCOES,
        TABLE_TREINOS,
        TABLE_AVALIACOES,
        TABLE_OBSERVACOES,
        TABLE_ANAMNESES,
        TABLE_PAGAMENTOS,
        TABLE_AGENDA,
        TABLE_MENSAGENS,
    ):
        try:
            _admin_client().table(table).delete().eq("aluno_id", aluno_id).execute()
            _invalidate_request_cache()
        except Exception as exc:
            app.logger.warning("Falha ao limpar %s do aluno %s: %s", table, aluno_id, exc)


def _delete_student_login(email: str) -> None:
\
\

    email = (email or "").strip().lower()
    if not email:
        return
    try:
        existing = _find_user_by_email(email)
        if existing["ok"] and existing["data"] and str(existing["data"].get("tipo_conta", "")).strip().lower() == "aluno":
            _delete(TABLE_USUARIOS, existing["data"]["id"])
    except Exception as exc:
        app.logger.warning("Falha ao remover login do aluno %s: %s", email, exc)


@app.post("/alunos/<aluno_id>/excluir")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def excluir_aluno(aluno_id: str):
    csrf_error = _require_csrf()
    if csrf_error:
        flash(csrf_error, "error")
        return redirect(url_for("alunos"))
    aluno = _owned_student_or_none(aluno_id)
    if not aluno:
        flash("Aluno nao encontrado.", "error")
        return redirect(url_for("alunos"))
    _delete_student_children(aluno_id)
    result = _delete(TABLE_ALUNOS, aluno_id)
    if result["ok"]:
        _delete_student_login(aluno.get("email"))
    flash("Aluno excluido com sucesso." if result["ok"] else (result["error"] or "Nao foi possivel excluir o aluno."), "success" if result["ok"] else "error")
    return redirect(url_for("alunos"))


STATUS_LABELS = {"ativo": "ativado", "inativo": "inativado", "online": "marcado como online"}


def _aplicar_movimentacao_drive(aluno_id: str, novo_status: str) -> None:
\

    aluno = _select_one(TABLE_ALUNOS, aluno_id).get("data") or {"id": aluno_id}
    grupo = STATUS_DRIVE_GROUP.get(_slug_status(novo_status), "")
    move = _drive_move_student_to_status(aluno, novo_status)
    if move.get("moved"):
        flash(f"Pasta do aluno movida para {grupo} no Google Drive.", "success")
    elif not move.get("ok") and move.get("error"):
        flash(f"Status atualizado, mas a pasta no Drive nao foi movida: {move['error']}", "error")


@app.post("/alunos/<aluno_id>/status")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def definir_aluno_status(aluno_id: str):
    csrf_error = _require_csrf()
    if csrf_error:
        flash(csrf_error, "error")
        return redirect(url_for("alunos"))


    aluno_row = _owned_student_or_none(aluno_id)
    if not aluno_row:
        flash("Aluno nao encontrado.", "error")
        return redirect(url_for("alunos"))
    novo_status = _slug_status(request.form.get("status") or "ativo")
    if novo_status not in {"ativo", "inativo", "online"}:
        novo_status = "ativo"
    status_anterior = _slug_status(aluno_row.get("status", "ativo"))
    result = _update(TABLE_ALUNOS, aluno_id, {"status": novo_status})
    if result["ok"]:
        flash(f"Aluno {STATUS_LABELS.get(novo_status, 'atualizado')} com sucesso.", "success")
        if status_anterior != novo_status:
            _aplicar_movimentacao_drive(aluno_id, novo_status)
    else:
        flash(result["error"] or "Nao foi possivel atualizar o status.", "error")
    return redirect(url_for("alunos"))


@app.post("/alunos/<aluno_id>/toggle-status")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def toggle_aluno_status(aluno_id: str):
    csrf_error = _require_csrf()
    if csrf_error:
        flash(csrf_error, "error")
        return redirect(url_for("alunos"))

    aluno_row = _owned_student_or_none(aluno_id)
    if not aluno_row:
        flash("Aluno nao encontrado.", "error")
        return redirect(url_for("alunos"))
    current_status = _slug_status(aluno_row.get("status", "ativo"))
    new_status = "inativo" if current_status == "ativo" else "ativo"
    result = _update(TABLE_ALUNOS, aluno_id, {"status": new_status})
    if result["ok"]:
        label = "inativado" if new_status == "inativo" else "ativado"
        flash(f"Aluno {label} com sucesso.", "success")
        _aplicar_movimentacao_drive(aluno_id, new_status)
    else:
        flash(result["error"] or "Nao foi possivel atualizar o status.", "error")
    return redirect(url_for("alunos"))


@app.post("/alunos/<aluno_id>/bloquear-acesso")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def alternar_bloqueio_acesso_aluno(aluno_id: str):
\
\
\
\

    csrf_error = _require_csrf()
    if csrf_error:
        flash(csrf_error, "error")
        return redirect(url_for("alunos"))
    aluno = _owned_student_or_none(aluno_id)
    if not aluno:
        flash("Aluno nao encontrado.", "error")
        return redirect(url_for("alunos"))
    bloquear = not _as_bool(aluno.get("acesso_bloqueado"))
    result = _update(TABLE_ALUNOS, aluno_id, {"acesso_bloqueado": bloquear})
    if not result["ok"] and _missing_column_error(result.get("error"), "acesso_bloqueado"):
        flash(
            "Para usar o bloqueio de acesso, rode a migracao "
            "supabase_migration_bloqueio_acesso.sql no Supabase (adiciona a coluna acesso_bloqueado).",
            "error",
        )
        return redirect(url_for("alunos"))
    if result["ok"]:
        nome = aluno.get("nome") or "O aluno"
        flash(
            f"Acesso de {nome} bloqueado. Ele nao consegue mais entrar ate voce liberar."
            if bloquear
            else f"Acesso de {nome} liberado. Ele ja pode entrar novamente.",
            "success",
        )
    else:
        flash(result.get("error") or "Nao foi possivel alterar o acesso do aluno.", "error")
    return redirect(url_for("alunos"))


def _send_email(to_email: str, subject: str, text_body: str, html_body: Optional[str] = None) -> Dict[str, Any]:

    if not to_email:
        return {"ok": False, "error": "Destinatario sem e-mail."}

    resend_api_key = os.getenv("RESEND_API_KEY", "").strip()
    if resend_api_key:
        sender = os.getenv("RESEND_FROM_EMAIL", "").strip()
        if not sender:
            return {"ok": False, "error": "Envio de e-mail nao configurado (defina RESEND_FROM_EMAIL)."}
        try:
            import resend

            resend.api_key = resend_api_key
            params = {
                "from": sender,
                "to": [to_email],
                "subject": subject,
                "text": text_body,
            }
            if html_body:
                params["html"] = html_body
            result = resend.Emails.send(params)
            return {"ok": True, "error": "", "data": result}
        except Exception as exc:
            app.logger.exception("Falha ao enviar e-mail via Resend")
            return {"ok": False, "error": str(exc)}

    host = os.getenv("SMTP_HOST", "").strip()
    if not host:
        return {"ok": False, "error": "Envio de e-mail nao configurado (defina RESEND_API_KEY e RESEND_FROM_EMAIL, ou SMTP_HOST, SMTP_PORT, SMTP_USER e SMTP_PASSWORD)."}

    port = int(os.getenv("SMTP_PORT", "587") or "587")
    user = os.getenv("SMTP_USER", "").strip()
    password = os.getenv("SMTP_PASSWORD", "")
    sender = os.getenv("SMTP_FROM", "").strip() or user
    use_ssl = os.getenv("SMTP_USE_SSL", "0").strip().lower() in {"1", "true", "yes", "on"}
    try:
        import smtplib
        from email.mime.multipart import MIMEMultipart
        from email.mime.text import MIMEText
        msg = MIMEMultipart("alternative")
        msg["Subject"] = subject
        msg["From"] = sender
        msg["To"] = to_email
        msg.attach(MIMEText(text_body, "plain", "utf-8"))
        if html_body:
            msg.attach(MIMEText(html_body, "html", "utf-8"))
        if use_ssl:
            server = smtplib.SMTP_SSL(host, port, timeout=20)
        else:
            server = smtplib.SMTP(host, port, timeout=20)
            server.starttls()
        if user:
            server.login(user, password)
        server.sendmail(sender, [to_email], msg.as_string())
        server.quit()
        return {"ok": True, "error": ""}
    except Exception as exc:
        app.logger.exception("Falha ao enviar e-mail")
        return {"ok": False, "error": str(exc)}


def _public_login_url() -> str:
\
\

    base = os.getenv("PUBLIC_BASE_URL", "").strip().rstrip("/")
    if base:
        return base + url_for("login")
    try:
        return url_for("login", _external=True)
    except Exception:
        return url_for("login")


def _send_login_email(nome: str, email: str, senha: str) -> Dict[str, Any]:

    login_url = _public_login_url()
    safe_nome = html.escape(nome or "")
    safe_email = html.escape(email or "")
    safe_senha = html.escape(senha or "")
    safe_login_url = html.escape(login_url or "", quote=True)
    subject = "Seu acesso ao CONFIE Personal"
    text_body = (
        f"Ola {nome},\n\n"
        f"Aqui estao seus dados de acesso ao CONFIE Personal:\n\n"
        f"Site: {login_url}\n"
        f"E-mail: {email}\n"
        f"Senha: {senha}\n\n"
        f"Recomendamos trocar a senha apos o primeiro acesso."
    )
    html_body = (
        f"<p>Ola {safe_nome},</p>"
        f"<p>Aqui estao seus dados de acesso ao <b>CONFIE Personal</b>:</p>"
        f"<ul>"
        f"<li><b>Site:</b> <a href=\"{safe_login_url}\">{safe_login_url}</a></li>"
        f"<li><b>E-mail:</b> {safe_email}</li>"
        f"<li><b>Senha:</b> {safe_senha}</li>"
        f"</ul>"
        f"<p>Recomendamos trocar a senha apos o primeiro acesso.</p>"
    )
    return _send_email(email, subject, text_body, html_body)


@app.post("/alunos/<aluno_id>/enviar-login")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def enviar_login_aluno(aluno_id: str):
    csrf_error = _require_csrf()
    if csrf_error:
        flash(csrf_error, "error")
        return redirect(url_for("alunos"))
    aluno = _owned_student_or_none(aluno_id)
    if not aluno:
        flash("Aluno nao encontrado.", "error")
        return redirect(url_for("alunos"))
    email = str(aluno.get("email") or "").strip().lower()
    if not email:
        flash("Este aluno nao tem e-mail cadastrado. Edite o aluno e informe um e-mail antes de enviar o login.", "error")
        return redirect(url_for("alunos"))
    nome = aluno.get("nome") or "Aluno"
    nova_senha = secrets.token_urlsafe(6)
    senha_hash = generate_password_hash(nova_senha)
    existing = _find_user_by_email(email)
    if existing["ok"] and existing["data"]:
        upd = _set_user_password_by_email(email, senha_hash)
        if not upd["ok"]:
            flash(upd["error"] or "Nao foi possivel atualizar o login do aluno.", "error")
            return redirect(url_for("alunos"))
    else:
        ins = _insert(TABLE_USUARIOS, {"nome": nome, "email": email, "tipo_conta": "Aluno", "senha_hash": senha_hash})
        if not ins["ok"]:
            flash(ins["error"] or "Nao foi possivel criar o login do aluno.", "error")
            return redirect(url_for("alunos"))
    envio = _send_login_email(nome, email, nova_senha)
    if envio["ok"]:
        flash(f"Login enviado para {email}.", "success")
    else:
        flash(f"Login atualizado, mas o e-mail nao foi enviado: {envio['error']}", "error")
    return redirect(url_for("alunos"))


def _gerar_login_aluno(aluno: Dict[str, Any], senha: str = "") -> Dict[str, Any]:
\
\
\
\
\
\
\
\

    email = str(aluno.get("email") or "").strip().lower()
    if not email:
        return {
            "ok": False,
            "error": "Este aluno nao tem e-mail cadastrado. O login do aluno usa o e-mail, entao edite o aluno e informe um e-mail antes de enviar o acesso.",
            "senha": "",
            "email": "",
            "nome": aluno.get("nome") or "Aluno",
        }
    nome = aluno.get("nome") or "Aluno"
    senha_final = (senha or "").strip() or SENHA_INICIAL_PADRAO
    senha_hash = generate_password_hash(senha_final)
    existing = _find_user_by_email(email)
    if existing["ok"] and existing["data"]:
        upd = _set_user_password_by_email(email, senha_hash)
        if not upd["ok"]:
            return {"ok": False, "error": upd["error"] or "Nao foi possivel atualizar o login do aluno.", "senha": "", "email": email, "nome": nome}
    else:
        ins = _insert(TABLE_USUARIOS, {"nome": nome, "email": email, "tipo_conta": "Aluno", "senha_hash": senha_hash})
        if not ins["ok"]:
            return {"ok": False, "error": ins["error"] or "Nao foi possivel criar o login do aluno.", "senha": "", "email": email, "nome": nome}
    return {"ok": True, "error": "", "senha": senha_final, "email": email, "nome": nome}


def _texto_login_whatsapp(nome: str, email: str, senha: str) -> str:

    return _aplicar_template_login(
        _load_lembrete_templates()["login"],
        nome=nome or "aluno(a)",
        email=email or "",
        senha=senha or "",
        site=_public_login_url(),
    )


@app.post("/alunos/<aluno_id>/enviar-login-whatsapp")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def enviar_login_aluno_whatsapp(aluno_id: str):
\
\
\
\
\
\
\

    csrf_error = _require_csrf()
    if csrf_error:
        session["wa_login_resultado"] = {"ok": False, "erro": csrf_error}
        return redirect(url_for("alunos") + "#wa-login")

    aluno = _owned_student_or_none(aluno_id)
    if not aluno:
        session["wa_login_resultado"] = {"ok": False, "erro": "Aluno nao encontrado."}
        return redirect(url_for("alunos") + "#wa-login")

    telefone = wa.normalizar_numero(aluno.get("telefone"))
    if not telefone:
        session["wa_login_resultado"] = {
            "ok": False,
            "erro": "Este aluno nao tem um WhatsApp valido cadastrado. Edite o aluno e informe o telefone com DDD (ex.: (51) 99999-8888).",
        }
        return redirect(url_for("alunos") + "#wa-login")


    credenciais = _gerar_login_aluno(aluno, request.form.get("senha", ""))
    if not credenciais["ok"]:
        session["wa_login_resultado"] = {"ok": False, "erro": credenciais["error"]}
        return redirect(url_for("alunos") + "#wa-login")

    texto = _texto_login_whatsapp(credenciais["nome"], credenciais["email"], credenciais["senha"])
    link = wa.link_click_to_chat(telefone, texto)
    if not link:
        session["wa_login_resultado"] = {"ok": False, "erro": "Nao foi possivel montar o link do WhatsApp para este numero."}
        return redirect(url_for("alunos") + "#wa-login")

    app.logger.info("Login do aluno %s preparado para envio por WhatsApp", credenciais["email"])
    session["wa_login_resultado"] = {
        "ok": True,
        "erro": "",
        "nome": credenciais["nome"],
        "email": credenciais["email"],
        "senha": credenciais["senha"],
        "link": link,
        "texto": texto,
    }
    return redirect(url_for("alunos") + "#wa-login")


@app.get("/treinos")
@app.get("/treinos.html")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def treinos():
    alunos_lista = _students()
    aluno_id = request.args.get("aluno_id", "")
    busca_aluno = request.args.get("busca_aluno", "").strip()
    treino_visualizacao_id = request.args.get("visualizar_treino_id", "")
    treino_edicao_id = request.args.get("editar_treino_id", "")
    treino_exclusao_id = request.args.get("excluir_treino_id", "")
    treino_copia_id = request.args.get("copiar_treino_id", "")
    alunos_filtrados = alunos_lista
    if busca_aluno:
        termo = busca_aluno.lower()
        alunos_filtrados = [
            aluno
            for aluno in alunos_lista
            if termo in str(aluno.get("nome", "")).lower() or termo in str(aluno.get("email", "")).lower()
        ]
    aluno_selecionado = next((aluno for aluno in alunos_lista if aluno["id"] == aluno_id), None)
    if aluno_selecionado:
        alunos_filtrados = [aluno_selecionado]
    todos_treinos = _trainings(aluno_selecionado["id"]) if aluno_selecionado else []
    if aluno_selecionado:
        for treino in todos_treinos:
            concluidos = _exercicios_concluidos(aluno_selecionado["id"], treino.get("id"))
            exercicios_marcados = [
                {**exercicio, "status_concluido": str(exercicio.get("id")) in concluidos}
                for exercicio in treino.get("exercicios_lista", [])
            ]
            treino["exercicios_lista"] = exercicios_marcados
            treino["exercicios"] = exercicios_marcados
    treinos_lista = [item for item in todos_treinos if item.get("status") != "Arquivado"]
    treinos_arquivados_lista = sorted(
        (item for item in todos_treinos if item.get("status") == "Arquivado"),
        key=lambda item: str(item.get("atualizado_em_raw") or ""),
        reverse=True,
    )
    treino_visualizacao = next((treino for treino in todos_treinos if treino["id"] == treino_visualizacao_id), {})
    treino_edicao = next((treino for treino in todos_treinos if treino["id"] == treino_edicao_id), {})
    treino_exclusao = next((treino for treino in todos_treinos if treino["id"] == treino_exclusao_id), {})
    treino_copia = next((treino for treino in todos_treinos if treino["id"] == treino_copia_id), {})
    return render_template(
        "treinos.html",
        alunos=alunos_lista,
        alunos_visiveis=alunos_filtrados,
        busca_aluno=busca_aluno,
        exercicios=sorted(_exercises(), key=lambda ex: _normalize_user_text(ex.get("nome") or "")),
        aluno_selecionado=aluno_selecionado,
        treinos=treinos_lista,
        treino_visualizacao=treino_visualizacao,
        treino_edicao=treino_edicao,
        treino_exclusao=treino_exclusao,
        treino_copia=treino_copia,
        historico_treinos_aluno=_treino_history(aluno_selecionado["id"]) if aluno_selecionado else [],
        treinos_arquivados_aluno=treinos_arquivados_lista,
        url_treinos_aluno_base="/treinos/aluno",
        visualizar_treino_base="/treinos",
        visualizar_treino_url_base="/treinos",
        criar_treino_url=url_for("criar_treino"),
        editar_treino_base="/treinos/editar",
        editar_treino_url_base="/treinos/editar",
        arquivar_treino_base="/treinos/arquivar",
        checkin_treino_base="/treinos",
        hoje_iso=_hoje_local().isoformat(),
        checkin_data_minima=(_hoje_local() - timedelta(days=CHECKIN_RETROATIVO_MAX_DIAS)).isoformat(),
        excluir_treino_base="/treinos/excluir",
        copiar_treino_base="/treinos/copiar",
        csrf_form_token=_csrf_token,
        dias_semana_opcoes=[{"valor": dia, "label": DIAS_SEMANA_LABELS[dia]} for dia in DIAS_SEMANA],
        **_personal_context("treinos"),
    )


@app.post("/treinos/<treino_id>/checkin")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def registrar_checkin_treino(treino_id: str):
\
\
\
\
\
\

    aluno_id = (request.form.get("aluno_id") or "").strip()
    destino = url_for("treinos", aluno_id=aluno_id) if aluno_id else url_for("treinos")
    csrf_error = _require_csrf()
    if csrf_error:
        flash(csrf_error, "error")
        return redirect(destino)
    if not _owned_student_or_none(aluno_id):
        flash("Aluno nao encontrado.", "error")
        return redirect(destino)
    treino = next(
        (item for item in _trainings(aluno_id) if str(item.get("id") or "") == str(treino_id)),
        None,
    )
    if not treino:
        flash("Treino nao encontrado para este aluno.", "error")
        return redirect(destino)


    fim, erro = _momento_checkin_informado(request.form.get("data"), request.form.get("hora"))
    if erro:
        flash(erro, "error")
        return redirect(destino)


    duracao_segundos = _minutos_para_segundos(request.form.get("minutos")) or 0
    result = _gravar_checkin_concluido(aluno_id, treino_id, fim, duracao_segundos)
    if result["ok"]:
        flash(
            "Check-in de {} registrado para {}{}{}. Para corrigir dia, horario ou tempo, use Agenda > Check-ins de hoje.".format(
                treino.get("nome") or "treino",
                treino.get("aluno_nome") or "o aluno",
                _descricao_dia_checkin(fim),
                f" ({_fmt_duracao(duracao_segundos)})" if duracao_segundos else "",
            ),
            "success",
        )
    else:
        flash(result["error"] or "Nao foi possivel registrar o check-in.", "error")
    return redirect(destino)


@app.get("/treinos/aluno/<aluno_id>")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def treinos_aluno(aluno_id: str):
    busca_aluno = request.args.get("busca_aluno", "").strip()
    return redirect(url_for("treinos", aluno_id=aluno_id, busca_aluno=busca_aluno))


@app.get("/treinos/<treino_id>")
@app.get("/treinos/<treino_id>/")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def visualizar_treino(treino_id: str):
    treino = next((item for item in _trainings() if item["id"] == treino_id), None)
    if not treino:
        flash("Treino nao encontrado.", "error")
        return redirect(url_for("treinos"))
    return redirect(url_for("treinos", aluno_id=treino.get("aluno_id", ""), visualizar_treino_id=treino_id) + "#visualizar-treino-modal")


@app.get("/treinos/visualizar")
@app.get("/treinos/visualizar/")
@login_required
def visualizar_treino_sem_id():
    return redirect(url_for("treinos"))


@app.get("/treinos/visualizar/<treino_id>")
@app.get("/treinos/visualizar/<treino_id>/")
@login_required
def visualizar_treino_legacy(treino_id: str):
    return visualizar_treino(treino_id)


@app.get("/treinos/novo")
@app.get("/treinos/novo/")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def abrir_criacao_treino():
    aluno_id = request.args.get("aluno_id", "")
    target = url_for("treinos", aluno_id=aluno_id) if aluno_id else url_for("treinos")
    return redirect(target + "#novo-treino-modal")


@app.post("/treinos/novo")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def criar_treino():
    csrf_error = _require_csrf()
    if csrf_error:
        flash(csrf_error, "error")
        return redirect(url_for("treinos"))
    aluno_id = request.form.get("aluno_id", "")
    if not _owned_student_or_none(aluno_id):
        flash("Aluno nao encontrado.", "error")
        return redirect(url_for("treinos"))
    exercicios_raw = request.form.get("exercicios_raw") or ""
    exercicios = [item.strip() for item in exercicios_raw.replace("\r", "\n").replace(";", "\n").split("\n") if item.strip()]
    dias_semana = [dia for dia in DIAS_SEMANA if dia in request.form.getlist("dias_semana")]
    payload = {
        "nome": request.form.get("nome"),
        "aluno_id": aluno_id,
        "observacoes": request.form.get("observacoes"),
        "exercicios_raw": exercicios_raw,
        "exercicios": exercicios,
        "dias_semana": dias_semana,

        "created_at": _agora_local().isoformat(),
    }
    result = _insert(TABLE_TREINOS, payload)

    if not result["ok"] and _missing_column_error(result["error"], "dias_semana"):
        payload.pop("dias_semana", None)
        result = _insert(TABLE_TREINOS, payload)
    if not result["ok"] and (
        _missing_column_error(result["error"], "nome")
        or _missing_column_error(result["error"], "exercicios")
        or _missing_column_error(result["error"], "exercicios_raw")
        or _missing_column_error(result["error"], "observacoes")
    ):
        result = _insert(
            TABLE_TREINOS,
            {
                "descricao": request.form.get("nome"),
                "aluno_id": aluno_id,
                "observacao": _build_legacy_training_observacao(exercicios_raw, request.form.get("observacoes")),
                "data_criacao": _hoje_local().isoformat(),
                "created_at": _agora_local().isoformat(),
            },
        )
    flash("Treino criado com sucesso." if result["ok"] else (result["error"] or "Nao foi possivel criar o treino."), "success" if result["ok"] else "error")
    return redirect(url_for("treinos", aluno_id=aluno_id))


@app.post("/treinos/editar/<treino_id>")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def editar_treino(treino_id: str):
    csrf_error = _require_csrf()
    if csrf_error:
        flash(csrf_error, "error")
        return redirect(url_for("treinos"))
    treino_atual = next((item for item in _trainings() if item["id"] == treino_id), None)
    aluno_id = request.form.get("aluno_id", "")
    if not treino_atual or not _owned_student_or_none(aluno_id):
        flash("Treino nao encontrado.", "error")
        return redirect(url_for("treinos"))
    exercicios_raw = request.form.get("exercicios_raw") or ""
    exercicios = [item.strip() for item in exercicios_raw.replace("\r", "\n").replace(";", "\n").split("\n") if item.strip()]
    dias_semana = [dia for dia in DIAS_SEMANA if dia in request.form.getlist("dias_semana")]
    payload = {
        "nome": request.form.get("nome"),
        "aluno_id": aluno_id,
        "observacoes": request.form.get("observacoes"),
        "exercicios_raw": exercicios_raw,
        "exercicios": exercicios,
        "dias_semana": dias_semana,
    }
    result = _update(TABLE_TREINOS, treino_id, payload)

    if not result["ok"] and _missing_column_error(result["error"], "dias_semana"):
        payload.pop("dias_semana", None)
        result = _update(TABLE_TREINOS, treino_id, payload)
    if not result["ok"] and (
        _missing_column_error(result["error"], "nome")
        or _missing_column_error(result["error"], "exercicios")
        or _missing_column_error(result["error"], "exercicios_raw")
        or _missing_column_error(result["error"], "observacoes")
    ):
        result = _update(
            TABLE_TREINOS,
            treino_id,
            {
                "descricao": request.form.get("nome"),
                "aluno_id": aluno_id,
                "observacao": _build_legacy_training_observacao(exercicios_raw, request.form.get("observacoes")),
            },
        )
    flash("Treino atualizado com sucesso." if result["ok"] else (result["error"] or "Nao foi possivel atualizar o treino."), "success" if result["ok"] else "error")
    return redirect(url_for("treinos", aluno_id=aluno_id))


@app.get("/treinos/editar")
@app.get("/treinos/editar/")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def abrir_edicao_treino_sem_id():
    return redirect(url_for("treinos"))


@app.get("/treinos/editar/<treino_id>")
@app.get("/treinos/editar/<treino_id>/")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def abrir_edicao_treino(treino_id: str):
    treino = next((item for item in _trainings() if item["id"] == treino_id), None)
    if not treino:
        flash("Treino nao encontrado.", "error")
        return redirect(url_for("treinos"))
    return redirect(url_for("treinos", aluno_id=treino.get("aluno_id", ""), editar_treino_id=treino_id) + "#editar-treino-modal")


@app.post("/treinos/excluir/<treino_id>")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def excluir_treino(treino_id: str):
    csrf_error = _require_csrf()
    if csrf_error:
        flash(csrf_error, "error")
        return redirect(url_for("treinos"))
    treino = next((item for item in _trainings() if item["id"] == treino_id), None)
    aluno_id = str(_first(treino or {}, "aluno_id", default=request.form.get("aluno_id", "")))
    if not treino:
        flash("Treino nao encontrado.", "error")
    else:
        result = _delete(TABLE_TREINOS, treino_id)
        flash("Treino excluido com sucesso." if result["ok"] else (result["error"] or "Nao foi possivel excluir o treino."), "success" if result["ok"] else "error")
    return redirect(url_for("treinos", aluno_id=aluno_id))


@app.post("/treinos/arquivar/<treino_id>")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def arquivar_treino(treino_id: str):
    csrf_error = _require_csrf()
    if csrf_error:
        flash(csrf_error, "error")
        return redirect(url_for("treinos"))
    treino = next((item for item in _trainings() if item["id"] == treino_id), None)
    aluno_id = str(_first(treino or {}, "aluno_id", default=request.form.get("aluno_id", "")))
    if not treino:
        flash("Treino nao encontrado.", "error")
    else:
        result = _update(TABLE_TREINOS, treino_id, {"status": "arquivado", "updated_at": datetime.utcnow().isoformat()})
        if not result["ok"] and (
            _missing_column_error(result["error"], "status") or _missing_column_error(result["error"], "updated_at")
        ):
            observacao_arquivada = _mark_legacy_training_archived(treino.get("observacao", ""))
            result = _update(TABLE_TREINOS, treino_id, {"observacao": observacao_arquivada})
        flash("Treino movido para arquivados." if result["ok"] else (result["error"] or "Nao foi possivel arquivar o treino."), "success" if result["ok"] else "error")
    return redirect(url_for("treinos", aluno_id=aluno_id))


@app.post("/treinos/copiar/<treino_id>")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def copiar_treino(treino_id: str):
\
\
\
\
\
\

    aluno_origem_id = (request.form.get("aluno_id") or "").strip()
    destino_erro = url_for("treinos", aluno_id=aluno_origem_id) if aluno_origem_id else url_for("treinos")
    csrf_error = _require_csrf()
    if csrf_error:
        flash(csrf_error, "error")
        return redirect(destino_erro)

    treino = next((item for item in _trainings() if str(item.get("id") or "") == str(treino_id)), None)
    if not treino:
        flash("Treino nao encontrado.", "error")
        return redirect(destino_erro)
    aluno_destino_id = (request.form.get("aluno_destino_id") or "").strip()
    aluno_destino = _owned_student_or_none(aluno_destino_id)
    if not aluno_destino:
        flash("Escolha o aluno que vai receber a copia do treino.", "error")
        return redirect(destino_erro)

    nome = (request.form.get("nome") or "").strip() or treino.get("nome") or "Treino"
    observacoes = treino.get("observacoes") or ""
    raw = treino.get("exercicios_raw")
    linhas = _linhas_exercicios_raw(raw)
    payload: Dict[str, Any] = {
        "nome": nome,
        "aluno_id": aluno_destino_id,
        "observacoes": observacoes,
        "dias_semana": list(treino.get("dias_semana") or []),
        "created_at": _agora_local().isoformat(),
    }
    if linhas is None:

        payload["exercicios"] = raw
        exercicios_raw = ""
    else:
        exercicios_raw = "\n".join(linhas)
        payload["exercicios_raw"] = exercicios_raw
        payload["exercicios"] = linhas

    result = _insert(TABLE_TREINOS, payload)
    if not result["ok"] and _missing_column_error(result["error"], "dias_semana"):
        payload.pop("dias_semana", None)
        result = _insert(TABLE_TREINOS, payload)
    if not result["ok"] and any(
        _missing_column_error(result["error"], coluna) for coluna in ("nome", "exercicios", "exercicios_raw", "observacoes")
    ):
        result = _insert(
            TABLE_TREINOS,
            {
                "descricao": nome,
                "aluno_id": aluno_destino_id,
                "observacao": _build_legacy_training_observacao(exercicios_raw, observacoes),
                "data_criacao": _hoje_local().isoformat(),
                "created_at": _agora_local().isoformat(),
            },
        )
    if not result["ok"]:
        flash(result["error"] or "Nao foi possivel copiar o treino.", "error")
        return redirect(destino_erro)

    flash(
        "Treino {} copiado para {}.".format(nome, aluno_destino.get("nome") or "o aluno"),
        "success",
    )
    return redirect(url_for("treinos", aluno_id=aluno_destino_id))


@app.route("/agenda", methods=["GET", "POST"])
@app.route("/agenda.html", methods=["GET", "POST"])
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def agenda():
    if request.method == "POST":
        csrf_error = _require_csrf()
        if csrf_error:
            flash(csrf_error, "error")
            return redirect(url_for("agenda"))
        tipo_registro = (request.form.get("tipo_registro") or "agendamento").strip().lower()
        aluno_id = request.form.get("aluno_id") or None
        inicio = _split_datetime_local(request.form.get("inicio"))
        termino_hora = (request.form.get("termino_hora") or "").strip()
        titulo = request.form.get("titulo", "").strip()
        observacoes = request.form.get("observacoes", "").strip()
        if not inicio["data"]:
            flash("Informe a data e horario da aula.", "error")
            return redirect(url_for("agenda"))
        if tipo_registro == "agendamento" and not aluno_id:
            flash("Selecione um aluno para agendar a aula.", "error")
            return redirect(url_for("agenda"))
        if tipo_registro == "agendamento" and not _owned_student_or_none(aluno_id):
            flash("Aluno nao encontrado.", "error")
            return redirect(url_for("agenda"))
        dev_write_error = _dev_personal_write_error()
        if dev_write_error:
            app.logger.error(dev_write_error)
            flash(dev_write_error, "error")
            return redirect(url_for("agenda"))
        status = "disponivel" if tipo_registro == "disponibilidade" else "agendado"
        titulo_padrao = "Horario disponivel" if status == "disponivel" else "Aula"
        payload = {
            "profissional_id": _current_personal_id(),
            "data": inicio["data"],
            "hora": inicio["hora"],
            "aluno_id": None if status == "disponivel" else aluno_id,
            "status": status,
            "observacao": _build_agenda_observacao(titulo or titulo_padrao, observacoes, termino_hora),
        }
        result = _insert(TABLE_AGENDA, payload)
        if result["ok"]:
            mensagem = "Horario disponivel criado com sucesso." if status == "disponivel" else "Aula agendada com sucesso."
            flash(mensagem, "success")
        else:
            flash(result["error"] or "Nao foi possivel salvar o horario.", "error")
        return redirect(url_for("agenda"))

    compromissos = _schedule_rows()
    for compromisso in compromissos:
        compromisso["pode_cancelar"] = compromisso["status_classe"] in {"agendado", "confirmado", "pendente"}
    total_compromissos = len([item for item in compromissos if item["status_classe"] != "cancelado"])
    alunos_lista = _students()


    treinos_por_aluno: Dict[str, List[Dict[str, Any]]] = {}
    for treino in _treinos_visiveis_por_id().values():
        if treino.get("status") == "Arquivado":
            continue
        treinos_por_aluno.setdefault(str(treino.get("aluno_id") or ""), []).append(
            {"id": treino.get("id"), "nome": treino.get("nome", "Treino")}
        )
    alunos_com_treinos = [
        {"id": aluno["id"], "nome": aluno["nome"], "treinos": treinos_por_aluno.get(str(aluno["id"]), [])}
        for aluno in alunos_lista
    ]
    return render_template(
        "agenda.html",
        compromissos=compromissos,
        alunos=alunos_lista,
        alunos_com_treinos=alunos_com_treinos,
        treinos_ao_vivo=_live_training_sessions(),
        concluidos_hoje=_recent_concluded_sessions(),
        total_compromissos=total_compromissos,
        lembretes_whatsapp_url=url_for("lembretes_whatsapp_manual"),
        lembretes_json_url=url_for("agenda_lembretes_json"),
        data_referencia=_fmt_date(_hoje_local().isoformat()),
        criar_aula_url=url_for("agenda"),
        confirmar_url_base="/agenda/confirmar",
        concluir_url_base="/agenda/concluir",
        cancelar_url_base="/agenda/cancelar",
        checkin_treino_url=url_for("agenda_iniciar_treino_ao_vivo"),
        registrar_treino_feito_url=url_for("agenda_registrar_treino_feito"),
        hoje_iso=_hoje_local().isoformat(),
        checkin_data_minima=(_hoje_local() - timedelta(days=CHECKIN_RETROATIVO_MAX_DIAS)).isoformat(),
        ontem_iso=(_hoje_local() - timedelta(days=1)).isoformat(),
        finalizar_treino_url_base="/agenda/treino",
        ajustar_treino_url_base="/agenda/treino",
        csrf_form_token=_csrf_token,
        **_personal_context("agenda"),
    )


@app.get("/agenda/nova")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def nova_aula_redirect():
    return redirect(url_for("agenda") + "#nova-aula")


@app.post("/agenda/confirmar/<agenda_id>")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def confirmar_agenda(agenda_id: str):
    csrf_error = _require_csrf()
    if csrf_error:
        flash(csrf_error, "error")
    elif not next((item for item in _schedule_rows() if item["id"] == agenda_id), None):
        flash("Aula nao encontrada.", "error")
    else:
        result = _update(TABLE_AGENDA, agenda_id, {"status": "confirmado"})
        flash("Aula confirmada." if result["ok"] else (result["error"] or "Nao foi possivel confirmar a aula."), "success" if result["ok"] else "error")
    return redirect(url_for("agenda"))


@app.post("/agenda/concluir/<agenda_id>")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def concluir_agenda(agenda_id: str):
    csrf_error = _require_csrf()
    if csrf_error:
        flash(csrf_error, "error")
    elif not next((item for item in _schedule_rows() if item["id"] == agenda_id), None):
        flash("Aula nao encontrada.", "error")
    else:
        result = _update(TABLE_AGENDA, agenda_id, {"status": "concluido"})
        flash("Aula concluida." if result["ok"] else (result["error"] or "Nao foi possivel concluir a aula."), "success" if result["ok"] else "error")
    return redirect(url_for("agenda"))


@app.post("/agenda/cancelar/<agenda_id>")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def cancelar_agenda(agenda_id: str):
    csrf_error = _require_csrf()
    if csrf_error:
        flash(csrf_error, "error")
    elif not next((item for item in _schedule_rows() if item["id"] == agenda_id), None):
        flash("Aula nao encontrada.", "error")
    else:
        result = _update(TABLE_AGENDA, agenda_id, {"status": "cancelado"})
        flash("Aula cancelada." if result["ok"] else (result["error"] or "Nao foi possivel cancelar a aula."), "success" if result["ok"] else "error")
    return redirect(url_for("agenda"))


def _owned_execucao_or_none(execucao_id: str) -> Optional[Dict[str, Any]]:

    execucao_id = str(execucao_id or "").strip()
    if not execucao_id:
        return None
    rows = _load_rows(TABLE_EXECUCOES, filters={"id": execucao_id})
    if not rows:
        return None
    row = rows[0]
    if not _owned_student_or_none(str(_first(row, "aluno_id", default=""))):
        return None
    return row


def _minutos_para_segundos(valor_min: Any, valor_seg: Any = None) -> Optional[int]:
\
\
\

    texto = str(valor_min or "").strip().lower().replace("min", "").strip()
    if not texto and valor_seg in (None, ""):
        return None
    minutos = 0.0
    segundos_extra = 0
    if ":" in texto:
        partes = texto.split(":", 1)
        try:
            minutos = float(partes[0] or 0)
            segundos_extra = int(float(partes[1] or 0))
        except (TypeError, ValueError):
            return None
    else:
        try:
            minutos = float(texto or 0)
        except (TypeError, ValueError):
            return None
        try:
            segundos_extra = int(float(valor_seg)) if valor_seg not in (None, "") else 0
        except (TypeError, ValueError):
            segundos_extra = 0
    total = int(round(minutos * 60)) + max(0, segundos_extra)
    if total < 0 or total > 24 * 60 * 60:
        return None
    return total


CHECKIN_RETROATIVO_MAX_DIAS = 365


def _parse_data_checkin(valor: Any) -> Optional[date]:

    texto = str(valor or "").strip()
    if not texto:
        return None
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d/%m/%y"):
        try:
            return datetime.strptime(texto, fmt).date()
        except ValueError:
            continue
    return None


def _parse_hora_checkin(valor: Any) -> Optional[tuple]:

    match = re.match(r"^(\d{1,2}):(\d{2})(?::\d{2})?$", str(valor or "").strip())
    if not match or int(match.group(1)) > 23 or int(match.group(2)) > 59:
        return None
    return int(match.group(1)), int(match.group(2))


def _validar_momento_checkin(momento: datetime) -> str:

    agora = _agora_local()
    if momento > agora + timedelta(minutes=1):
        return "O check-in nao pode ficar no futuro."
    if momento.date() < agora.date() - timedelta(days=CHECKIN_RETROATIVO_MAX_DIAS):
        return f"So da para lancar check-in de ate {CHECKIN_RETROATIVO_MAX_DIAS} dias atras."
    return ""


def _momento_checkin_informado(data_raw: Any, hora_raw: Any) -> tuple:
\
\
\
\

    agora = _agora_local()
    data_texto = str(data_raw or "").strip()
    hora_texto = str(hora_raw or "").strip()
    if not data_texto and not hora_texto:
        return agora, ""
    dia = agora.date()
    if data_texto:
        dia = _parse_data_checkin(data_texto)
        if not dia:
            return None, "Data invalida. Use o formato DD/MM/AAAA."
    if hora_texto:
        hora_minuto = _parse_hora_checkin(hora_texto)
        if not hora_minuto:
            return None, "Horario invalido. Use o formato HH:MM."
    elif dia == agora.date():
        return agora, ""
    else:
        hora_minuto = (agora.hour, agora.minute)
    momento = datetime(dia.year, dia.month, dia.day, hora_minuto[0], hora_minuto[1])
    erro = _validar_momento_checkin(momento)
    return (None, erro) if erro else (momento, "")


def _descricao_dia_checkin(momento: Optional[datetime]) -> str:

    if not momento:
        return ""
    hoje = _hoje_local()
    if momento.date() == hoje:
        return ""
    quando = "ontem" if momento.date() == hoje - timedelta(days=1) else "em " + momento.strftime("%d/%m/%Y")
    return f" {quando} as {momento.strftime('%H:%M')}"


def _gravar_checkin_concluido(aluno_id: str, treino_id: str, fim: datetime, duracao_segundos: int) -> Dict[str, Any]:
\
\
\
\

    duracao_segundos = max(0, int(duracao_segundos or 0))
    return _insert_execucao_defensivo(
        {
            "aluno_id": aluno_id,
            "treino_id": treino_id,
            "status": "concluido",
            "serie_registrada": False,
            "iniciado_em": (fim - timedelta(seconds=duracao_segundos)).isoformat(),
            "concluido_em": fim.isoformat(),
            "duracao_segundos": duracao_segundos,
            "registrado_por": _current_personal_id(),
            "created_at": _agora_local().isoformat(),
        }
    )


@app.post("/agenda/treino/iniciar")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def agenda_iniciar_treino_ao_vivo():
\
\
\

    csrf_error = _require_csrf()
    if csrf_error:
        flash(csrf_error, "error")
        return redirect(url_for("agenda"))
    aluno_id = (request.form.get("aluno_id") or "").strip()
    treino_id = (request.form.get("treino_id") or "").strip()
    aluno = _owned_student_or_none(aluno_id)
    if not aluno:
        flash("Selecione um aluno para fazer o check-in.", "error")
        return redirect(url_for("agenda"))
    if not treino_id:
        flash("Selecione o treino do aluno para fazer o check-in.", "error")
        return redirect(url_for("agenda"))
    if treino_id not in {str(t.get("id") or "") for t in _trainings(aluno_id)}:
        flash("Treino nao encontrado para este aluno.", "error")
        return redirect(url_for("agenda"))
    if _find_live_execucao(aluno_id, treino_id):
        flash(f"{aluno.get('nome', 'O aluno')} ja esta com um treino em andamento.", "error")
        return redirect(url_for("agenda"))
    result = _abrir_execucao_ao_vivo(aluno_id, treino_id, registrado_por=_current_personal_id())
    if result["ok"]:
        flash(f"Check-in feito. O treino de {aluno.get('nome', 'o aluno')} comecou agora.", "success")
    else:
        flash(result.get("error") or "Nao foi possivel fazer o check-in.", "error")
    return redirect(url_for("agenda"))


@app.post("/agenda/treino/registrar")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def agenda_registrar_treino_feito():
\
\
\

    csrf_error = _require_csrf()
    if csrf_error:
        flash(csrf_error, "error")
        return redirect(url_for("agenda"))
    aluno_id = (request.form.get("aluno_id") or "").strip()
    treino_id = (request.form.get("treino_id") or "").strip()
    aluno = _owned_student_or_none(aluno_id)
    if not aluno:
        flash("Selecione um aluno para registrar o treino.", "error")
        return redirect(url_for("agenda"))
    treino = next((t for t in _trainings(aluno_id) if str(t.get("id") or "") == treino_id), None) if treino_id else None
    if not treino:
        flash("Selecione o treino do aluno para registrar.", "error")
        return redirect(url_for("agenda"))
    if not str(request.form.get("data") or "").strip():
        flash("Informe o dia em que o aluno fez o treino.", "error")
        return redirect(url_for("agenda"))
    fim, erro = _momento_checkin_informado(request.form.get("data"), request.form.get("hora"))
    if erro:
        flash(erro, "error")
        return redirect(url_for("agenda"))
    minutos_raw = request.form.get("minutos")
    duracao_segundos = _minutos_para_segundos(minutos_raw)
    if duracao_segundos is None and str(minutos_raw or "").strip():
        flash("Tempo invalido. Informe os minutos do treino (ex.: 45).", "error")
        return redirect(url_for("agenda"))
    result = _gravar_checkin_concluido(aluno_id, treino_id, fim, duracao_segundos or 0)
    if result["ok"]:
        flash(
            "Check-in de {} registrado para {}{}{}.".format(
                treino.get("nome") or "treino",
                aluno.get("nome", "o aluno"),
                _descricao_dia_checkin(fim) or f" hoje as {fim.strftime('%H:%M')}",
                f" ({_fmt_duracao(duracao_segundos)})" if duracao_segundos else "",
            ),
            "success",
        )
    else:
        flash(result.get("error") or "Nao foi possivel registrar o treino.", "error")
    return redirect(url_for("agenda"))


@app.post("/agenda/treino/<execucao_id>/finalizar")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def agenda_finalizar_treino_ao_vivo(execucao_id: str):
\
\
\
\

    csrf_error = _require_csrf()
    if csrf_error:
        flash(csrf_error, "error")
        return redirect(url_for("agenda"))
    row = _owned_execucao_or_none(execucao_id)
    if not row:
        flash("Treino nao encontrado.", "error")
        return redirect(url_for("agenda"))
    if _slug_status(_first(row, "status", default="")) != "em_andamento":
        flash("Este treino ja foi finalizado.", "error")
        return redirect(url_for("agenda"))
    agora = _agora_local()
    minutos_informado = _minutos_para_segundos(request.form.get("minutos"), request.form.get("segundos"))
    duracao_segundos = minutos_informado if minutos_informado is not None else _elapsed_execucao_ao_vivo(row)
    result = _update_execucao_defensivo(
        execucao_id,
        {
            "status": "concluido",
            "concluido_em": agora.isoformat(),
            "duracao_segundos": duracao_segundos,
            "registrado_por": _current_personal_id(),
        },
    )
    if result["ok"]:
        flash(f"Check-out feito. Treino registrado com {_fmt_duracao(duracao_segundos) or '0s'}.", "success")
    else:
        flash(result.get("error") or "Nao foi possivel finalizar o treino.", "error")
    return redirect(url_for("agenda"))


@app.post("/agenda/treino/<execucao_id>/ajustar")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def agenda_ajustar_tempo_treino(execucao_id: str):
\
\
\
\
\
\
\
\

    destino = _destino_seguro(request.form.get("voltar"), url_for("agenda"))
    csrf_error = _require_csrf()
    if csrf_error:
        flash(csrf_error, "error")
        return redirect(destino)
    row = _owned_execucao_or_none(execucao_id)
    if not row or not (
        _e_conclusao_de_treino(row) or _slug_status(_first(row, "status", default="")) == "em_andamento"
    ):
        flash("Treino nao encontrado.", "error")
        return redirect(destino)
    ok, mensagem = _ajustar_checkin(execucao_id, row, request.form)
    flash(mensagem, "success" if ok else "error")
    return redirect(destino)


def _destino_seguro(valor: Any, padrao: str) -> str:

    texto = str(valor or "").strip()
    if texto.startswith("/") and not texto.startswith("//") and "\\" not in texto:
        return texto
    return padrao


def _ajustar_checkin(execucao_id: str, row: Dict[str, Any], form: Any) -> tuple:
\
\
\

    minutos_raw = form.get("minutos")
    hora_raw = (form.get("hora") or "").strip()
    data_raw = (form.get("data") or "").strip()
    duracao_segundos = _minutos_para_segundos(minutos_raw, form.get("segundos"))
    if duracao_segundos is None and str(minutos_raw or "").strip():
        return False, "Tempo invalido. Informe os minutos do treino (ex.: 45)."
    concluido = _slug_status(_first(row, "status", default="")) == "concluido"
    fim_dt = _parse_naive_iso(_first(row, "concluido_em", "created_at", default=""))

    novo_fim: Optional[datetime] = None
    if (hora_raw or data_raw) and concluido and fim_dt:
        candidato = fim_dt
        if hora_raw:
            hora_minuto = _parse_hora_checkin(hora_raw)
            if not hora_minuto:
                return False, "Horario invalido. Use o formato HH:MM."
            candidato = candidato.replace(hour=hora_minuto[0], minute=hora_minuto[1], second=0, microsecond=0)
        if data_raw:


            novo_dia = _parse_data_checkin(data_raw)
            if not novo_dia:
                return False, "Data invalida. Use o formato DD/MM/AAAA."
            candidato = candidato.replace(year=novo_dia.year, month=novo_dia.month, day=novo_dia.day)
        mudou = (candidato.date(), candidato.strftime("%H:%M")) != (fim_dt.date(), fim_dt.strftime("%H:%M"))
        if mudou:
            erro = _validar_momento_checkin(candidato)
            if erro:
                return False, erro
            novo_fim = candidato.replace(second=0, microsecond=0)

    if duracao_segundos is None and novo_fim is None:
        return False, "Nada para alterar: informe o tempo, o dia ou o horario do treino."

    payload: Dict[str, Any] = {}
    if duracao_segundos is not None:
        payload["duracao_segundos"] = duracao_segundos


    if concluido and fim_dt:
        fim_final = novo_fim or fim_dt
        if novo_fim:
            payload["concluido_em"] = novo_fim.isoformat()
        if duracao_segundos is None:
            try:
                duracao_atual = max(0, int(_first(row, "duracao_segundos", default=0) or 0))
            except (TypeError, ValueError):
                duracao_atual = 0
        else:
            duracao_atual = duracao_segundos
        payload["iniciado_em"] = (fim_final - timedelta(seconds=duracao_atual)).isoformat()
    result = _update_execucao_defensivo(execucao_id, payload)
    if result["ok"]:
        partes = []
        if duracao_segundos is not None:
            partes.append(f"tempo {_fmt_duracao(duracao_segundos) or '0s'}")
        if novo_fim:
            dia_mudou = bool(fim_dt) and novo_fim.date() != fim_dt.date()
            partes.append(
                f"termino em {novo_fim.strftime('%d/%m/%Y')} as {novo_fim.strftime('%H:%M')}"
                if dia_mudou
                else f"termino as {novo_fim.strftime('%H:%M')}"
            )
        return True, "Check-in corrigido: " + " e ".join(partes) + "."
    return False, result.get("error") or "Nao foi possivel ajustar o check-in."


@app.post("/agenda/treino/<execucao_id>/remover")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def agenda_remover_checkin_treino(execucao_id: str):
\
\
\

    destino = _destino_seguro(request.form.get("voltar"), url_for("agenda"))
    csrf_error = _require_csrf()
    if csrf_error:
        flash(csrf_error, "error")
        return redirect(destino)
    row = _owned_execucao_or_none(execucao_id)
    em_andamento = bool(row) and _slug_status(_first(row, "status", default="")) == "em_andamento"
    if not row or row.get("serie_registrada") or not (em_andamento or _e_conclusao_de_treino(row)):
        flash("Check-in não encontrado.", "error")
        return redirect(destino)
    result = _delete(TABLE_EXECUCOES, str(row.get("id") or execucao_id))
    if result["ok"]:
        flash("Check-in removido.", "success")
    else:
        flash(result.get("error") or "Não foi possível remover o check-in.", "error")
    return redirect(destino)


@app.route("/avaliacoes", methods=["GET", "POST"])
@app.route("/avaliacoes.html", methods=["GET", "POST"])
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def avaliacoes():
    if request.method == "POST":


        avaliacao_id_do_form = (request.form.get("avaliacao_id") or "").strip()
        if avaliacao_id_do_form:
            return _salvar_edicao_avaliacao(avaliacao_id_do_form)

        csrf_error = _require_csrf()
        if csrf_error:
            flash(csrf_error, "error")
            return redirect(url_for("avaliacoes"))
        aluno_id = request.form.get("aluno_id")
        if not _owned_student_or_none(aluno_id):
            flash("Aluno nao encontrado.", "error")
            return redirect(url_for("avaliacoes"))
        payload = _avaliacao_form_payload(aluno_id)
        result = _insert(TABLE_AVALIACOES, payload)
        flash("Avaliacao salva com sucesso." if result["ok"] else (result["error"] or "Nao foi possivel salvar a avaliacao."), "success" if result["ok"] else "error")
        return redirect(url_for("avaliacoes", aluno_id=aluno_id))

    alunos_lista = _students()
    aluno_id = request.args.get("aluno_id", "")
    aluno_selecionado = next((item for item in alunos_lista if item["id"] == aluno_id), None)


    avaliacoes_lista = _assessments(aluno_selecionado["id"]) if aluno_selecionado else []
    avaliacao_atual = avaliacoes_lista[0] if avaliacoes_lista else {}
    medidas = []
    if avaliacao_atual:
        medidas = [
            {"nome": "Tricipital", "valor": _first(avaliacao_atual, "tricipital", default="—")},
            {"nome": "Subscapular", "valor": _first(avaliacao_atual, "subscapular", default="—")},
            {"nome": "Suprailiaca", "valor": _first(avaliacao_atual, "suprailiaca", default="—")},
            {"nome": "Abdominal", "valor": _first(avaliacao_atual, "abdominal", default="—")},
            {"nome": "Peitoral", "valor": _first(avaliacao_atual, "peitoral", default="—")},
            {"nome": "Coxa", "valor": _first(avaliacao_atual, "coxa", default="—")},
            {"nome": "Perna", "valor": _first(avaliacao_atual, "perna", default="—")},
            {"nome": "Braco direito", "valor": _first(avaliacao_atual, "braco_direito", default="—")},
            {"nome": "Peitoral", "valor": _first(avaliacao_atual, "peitoral_circ", default="—")},
            {"nome": "Cintura", "valor": _first(avaliacao_atual, "cintura", default="—")},
            {"nome": "Quadril", "valor": _first(avaliacao_atual, "quadril", default="—")},
            {"nome": "Coxa direita", "valor": _first(avaliacao_atual, "coxa_direita", default="—")},
            {"nome": "Perna direita", "valor": _first(avaliacao_atual, "perna_direita", default="—")},
        ]
    return render_template(
        "avaliacoes.html",
        alunos=alunos_lista,
        aluno_selecionado=aluno_selecionado,
        avaliacao=avaliacao_atual,
        avaliacao_atual=avaliacao_atual,
        historico=avaliacoes_lista,
        historico_avaliacoes=avaliacoes_lista,
        medidas=medidas,
        avaliacao_fotos=_google_assessment_photos_context(aluno_selecionado),
        avaliacao_descricao="Uma leitura mais elegante e rapida da composicao corporal e das medidas coletadas.",
        criar_avaliacao_url=url_for("avaliacoes"),
        editar_avaliacao_url=url_for("editar_avaliacao_form"),
        csrf_form_token=_csrf_token,
        **_personal_context("avaliacoes"),
    )


def _avaliacao_form_payload(aluno_id: str) -> Dict[str, Any]:

    dobras = {campo: request.form.get(campo) for campo in DOBRAS_TODAS}


    data_avaliacao = request.form.get("data") or _hoje_local().isoformat()


    aluno = _owned_student_or_none(aluno_id) or {}
    sexo = request.form.get("sexo") or aluno.get("sexo") or ""
    idade: Any = request.form.get("idade")
    if not str(idade or "").strip():
        idade_cadastro = _idade_na_data(aluno.get("data_nascimento_iso"), data_avaliacao)
        if idade_cadastro is not None:
            idade = idade_cadastro


    gordura_calculada = _percentual_gordura_ymca(sexo, idade, dobras)
    gordura = gordura_calculada if gordura_calculada is not None else request.form.get("gordura")


    gordura_recomendada = _to_float(request.form.get("gordura_recomendada"))
    if gordura_recomendada is None:
        gordura_recomendada = GORDURA_RECOMENDADA_PADRAO["F" if _e_feminino(sexo) else "M"]

    return {
        "aluno_id": aluno_id,
        "data": data_avaliacao,
        "sexo": sexo,
        "peso": request.form.get("peso"),
        "estatura": request.form.get("estatura"),
        "idade": idade,
        "gordura": gordura,
        "gordura_recomendada": gordura_recomendada,
        "tricipital": request.form.get("tricipital"),
        "subscapular": request.form.get("subscapular"),
        "suprailiaca": request.form.get("suprailiaca"),
        "abdominal": request.form.get("abdominal"),
        "peitoral": request.form.get("peitoral"),
        "coxa": request.form.get("coxa"),
        "perna": request.form.get("perna"),
        "braco_direito": request.form.get("braco_direito"),
        "peitoral_circ": request.form.get("peitoral_circ"),
        "cintura": request.form.get("cintura"),
        "quadril": request.form.get("quadril"),
        "coxa_direita": request.form.get("coxa_direita"),
        "perna_direita": request.form.get("perna_direita"),
        "observacao": request.form.get("observacoes"),
    }


def _owned_assessment_or_none(avaliacao_id: str) -> Optional[Dict[str, Any]]:

    result = _select_one(TABLE_AVALIACOES, avaliacao_id)
    avaliacao = result["data"] if result["ok"] else None
    if not avaliacao:
        return None
    aluno_id = str(_first(avaliacao, "aluno_id", default=""))
    if not aluno_id or not _owned_student_or_none(aluno_id):
        return None
    return avaliacao


def _salvar_edicao_avaliacao(avaliacao_id: str):

    csrf_error = _require_csrf()
    if csrf_error:
        flash(csrf_error, "error")
        return redirect(url_for("avaliacoes"))

    avaliacao = _owned_assessment_or_none(avaliacao_id)
    if not avaliacao:
        flash("Avaliacao nao encontrada.", "error")
        return redirect(url_for("avaliacoes"))

    aluno_id = request.form.get("aluno_id") or str(_first(avaliacao, "aluno_id", default=""))
    if not _owned_student_or_none(aluno_id):
        flash("Aluno nao encontrado.", "error")
        return redirect(url_for("avaliacoes"))

    payload = _avaliacao_form_payload(aluno_id)


    if not (request.form.get("data") or "").strip():
        payload["data"] = _first(avaliacao, "data", default=payload.get("data"))
    result = _update(TABLE_AVALIACOES, avaliacao_id, payload)
    flash(
        "Avaliacao atualizada com sucesso." if result["ok"] else (result["error"] or "Nao foi possivel atualizar a avaliacao."),
        "success" if result["ok"] else "error",
    )
    return redirect(url_for("avaliacoes", aluno_id=aluno_id))


@app.post("/avaliacoes/<avaliacao_id>/editar")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def editar_avaliacao(avaliacao_id: str):
    return _salvar_edicao_avaliacao(avaliacao_id)


@app.post("/avaliacoes/editar")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def editar_avaliacao_form():
\
\
\
\
\
\
\
\

    avaliacao_id = (request.form.get("avaliacao_id") or "").strip()
    if not avaliacao_id:
        flash(
            "Nao foi possivel identificar qual avaliacao editar. Recarregue a pagina e tente de novo.",
            "error",
        )
        return redirect(url_for("avaliacoes", aluno_id=request.form.get("aluno_id") or None))
    return _salvar_edicao_avaliacao(avaliacao_id)


@app.post("/avaliacoes/<avaliacao_id>/excluir")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def excluir_avaliacao(avaliacao_id: str):
    csrf_error = _require_csrf()
    if csrf_error:
        flash(csrf_error, "error")
        return redirect(url_for("avaliacoes"))

    avaliacao = _owned_assessment_or_none(avaliacao_id)
    if not avaliacao:
        flash("Avaliacao nao encontrada.", "error")
        return redirect(url_for("avaliacoes"))

    aluno_id = str(_first(avaliacao, "aluno_id", default=""))
    result = _delete(TABLE_AVALIACOES, avaliacao_id)
    flash(
        "Avaliacao excluida com sucesso." if result["ok"] else (result["error"] or "Nao foi possivel excluir a avaliacao."),
        "success" if result["ok"] else "error",
    )
    return redirect(url_for("avaliacoes", aluno_id=aluno_id))


@app.post("/avaliacoes/fotos/<aluno_id>/upload")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def upload_fotos_avaliacao(aluno_id: str):
    csrf_error = _require_csrf()
    if csrf_error:
        flash(csrf_error, "error")
        return redirect(url_for("avaliacoes", aluno_id=aluno_id) + "#fotos-avaliacao")

    aluno = next((item for item in _students() if str(item.get("id")) == str(aluno_id)), None)
    if not aluno:
        flash("Aluno nao encontrado para anexar fotos.", "error")
        return redirect(url_for("avaliacoes") + "#fotos-avaliacao")

    fotos = [foto for foto in request.files.getlist("fotos") if foto and foto.filename]
    if not fotos:
        flash("Selecione pelo menos uma foto da avaliacao fisica.", "error")
        return redirect(url_for("avaliacoes", aluno_id=aluno_id) + "#fotos-avaliacao")

    drive = _drive_service_from_current_user()
    if not drive["service"]:
        flash(drive["error"] or "Google Drive ainda nao esta conectado.", "error")
        return redirect(url_for("avaliacoes", aluno_id=aluno_id) + "#fotos-avaliacao")

    try:
        folder_id = _drive_assessment_photo_folder_id(drive["service"], aluno)
        uploaded = 0
        for foto in fotos:
            if foto.mimetype and not foto.mimetype.startswith("image/"):
                continue
            filename = secure_filename(foto.filename) or "foto-avaliacao"
            payload = BytesIO(foto.read())
            media = MediaIoBaseUpload(
                payload,
                mimetype=foto.mimetype or "image/jpeg",
                resumable=False,
            )
            uploaded_file = drive["service"].files().create(
                body={"name": filename, "parents": [folder_id]},
                media_body=media,
                fields="id, name, mimeType, createdTime, modifiedTime, webViewLink, webContentLink",
            ).execute()
            _upsert_cached_drive_file(folder_id, uploaded_file)
            uploaded += 1
        if uploaded:
            flash(f"{uploaded} foto(s) enviada(s) para a pasta de avaliacao fisica no Google Drive.", "success")
        else:
            flash("Envie apenas arquivos de imagem para as fotos da avaliacao fisica.", "error")
    except HttpError as exc:
        flash(f"Falha ao enviar fotos para o Google Drive: {exc}", "error")
    except Exception as exc:
        app.logger.exception("Erro ao enviar fotos de avaliacao para o Google Drive")
        flash(f"Nao foi possivel enviar as fotos: {exc}", "error")
    return redirect(url_for("avaliacoes", aluno_id=aluno_id, atualizar_drive=1) + "#lista-fotos-avaliacao")


@app.get("/avaliacoes/fotos/<file_id>/download")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def baixar_foto_avaliacao(file_id: str):
    return _send_drive_file_download(file_id, url_for("avaliacoes") + "#fotos-avaliacao")


@app.post("/avaliacoes/fotos/<aluno_id>/<file_id>/excluir")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def excluir_foto_avaliacao(aluno_id: str, file_id: str):
    csrf_error = _require_csrf()
    if csrf_error:
        flash(csrf_error, "error")
        return redirect(url_for("avaliacoes", aluno_id=aluno_id) + "#lista-fotos-avaliacao")
    if not _owned_student_or_none(aluno_id):
        flash("Aluno nao encontrado.", "error")
        return redirect(url_for("avaliacoes") + "#fotos-avaliacao")
    result = _trash_drive_file(file_id)
    flash(result.get("message") or result.get("error") or "Nao foi possivel excluir a foto.", "success" if result["ok"] else "error")
    return redirect(url_for("avaliacoes", aluno_id=aluno_id, atualizar_drive=1) + "#lista-fotos-avaliacao")


@app.get("/avaliacoes/<avaliacao_id>/pdf")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def exportar_avaliacao_pdf(avaliacao_id: str):
    result = _select_one(TABLE_AVALIACOES, avaliacao_id)
    if not result["ok"] or not result["data"]:
        flash("Avaliacao nao encontrada.", "error")
        return redirect(url_for("avaliacoes"))
    avaliacao = next((item for item in _assessments(_first(result["data"], "aluno_id", default=None)) if item.get("id") == avaliacao_id), None)
    if not avaliacao:
        flash("Nao foi possivel montar o laudo da avaliacao.", "error")
        return redirect(url_for("avaliacoes"))
    try:
        pdf_buffer = _avaliacao_pdf_document(avaliacao)
    except ModuleNotFoundError:
        flash("A biblioteca de PDF ainda nao esta instalada. Rode pip install -r requirements.txt.", "error")
        return redirect(url_for("avaliacoes", aluno_id=avaliacao.get("aluno_id", "")))
    filename = f"laudo-avaliacao-{_safe_pdf_filename(avaliacao.get('aluno_nome'))}-{_safe_pdf_filename(avaliacao.get('data'))}.pdf"
    return send_file(pdf_buffer, mimetype="application/pdf", as_attachment=True, download_name=filename)


@app.get("/aluno/avaliacao/<avaliacao_id>/pdf")
@login_required
@role_required("Aluno")
def exportar_avaliacao_pdf_aluno(avaliacao_id: str):
    aluno = _current_student_row() or {}
    aluno_id = str(aluno.get("id") or "").strip()
    if not aluno_id:
        flash("Seu perfil nao esta vinculado a um aluno. Fale com seu personal.", "error")
        return redirect(url_for("evolucao_aluno"))
    historico = _assessments(aluno_id)
    avaliacao = next((item for item in historico if str(item.get("id")) == avaliacao_id), None)
    if not avaliacao:
        flash("Avaliacao nao encontrada ou nao pertence ao seu perfil.", "error")
        return redirect(url_for("evolucao_aluno"))
    try:

        pdf_buffer = _avaliacao_pdf_document(avaliacao, para_aluno=True)
    except ModuleNotFoundError:
        flash("A biblioteca de PDF ainda nao esta instalada no servidor.", "error")
        return redirect(url_for("evolucao_aluno"))
    filename = f"minha-avaliacao-{_safe_pdf_filename(avaliacao.get('data'), fallback='avaliacao')}.pdf"
    return send_file(pdf_buffer, mimetype="application/pdf", as_attachment=True, download_name=filename)


def _fetch_image_reader(url: str, *, timeout: int = 6, max_bytes: int = 8 * 1024 * 1024) -> Any:
    from reportlab.lib.utils import ImageReader

    parsed = urlparse(url or "")
    if parsed.scheme not in ("http", "https"):
        return None
    try:
        request = UrlRequest(url, headers={"User-Agent": "Mozilla/5.0"})
        with urlopen(request, timeout=timeout) as response:
            data = response.read(max_bytes + 1)
        if not data or len(data) > max_bytes:
            return None
        return ImageReader(BytesIO(data))
    except Exception:
        return None


def _treino_pdf_document(treino: Dict[str, Any]) -> BytesIO:
    from reportlab.lib.colors import HexColor
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.units import mm
    from reportlab.pdfgen import canvas

    buffer = BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=A4)
    pdf.setTitle("Planilha de Treino")
    pdf.setAuthor(BRAND_NAME)

    W, H = A4
    orange  = HexColor("#ff5a0a")
    black   = HexColor("#111216")
    muted   = HexColor("#5d606b")
    border  = HexColor("#d4d7de")
    bg_row  = HexColor("#f7f8fa")

    nome_treino  = str(treino.get("nome") or "Treino").strip()
    aluno_nome   = str(treino.get("aluno_nome") or "Aluno").strip()
    grupo        = str(treino.get("grupo_muscular") or "Personalizado").strip()
    exercicios   = treino.get("exercicios_lista") or treino.get("exercicios") or []
    observacoes  = str(treino.get("observacoes") or "").strip()
    atualizado   = str(treino.get("atualizado_em") or "").strip()

    margin = 20 * mm
    content_w = W - 2 * margin
    y = H - 20 * mm


    pdf.setFillColor(orange)
    pdf.rect(0, H - 38 * mm, W, 38 * mm, fill=1, stroke=0)
    pdf.setFillColor(HexColor("#ffffff"))
    pdf.setFont("Helvetica-Bold", 20)
    pdf.drawString(margin, H - 18 * mm, BRAND_NAME)
    pdf.setFont("Helvetica", 10)
    pdf.drawString(margin, H - 25 * mm, "Planilha de Treino")
    from datetime import datetime as _dt
    pdf.drawRightString(W - margin, H - 18 * mm, _dt.now().strftime("%d/%m/%Y"))

    y = H - 44 * mm


    pdf.setFillColor(HexColor("#f3f4f6"))
    pdf.rect(margin, y - 22 * mm, content_w, 22 * mm, fill=1, stroke=0)
    pdf.setFillColor(muted)
    pdf.setFont("Helvetica", 8)
    pdf.drawString(margin + 4 * mm, y - 6 * mm, "ALUNO")
    pdf.drawString(margin + content_w * 0.42 + 4 * mm, y - 6 * mm, "TREINO")
    pdf.drawString(margin + content_w * 0.72 + 4 * mm, y - 6 * mm, "GRUPO MUSCULAR")
    pdf.setFillColor(black)
    pdf.setFont("Helvetica-Bold", 11)
    pdf.drawString(margin + 4 * mm, y - 13 * mm, aluno_nome[:36])
    pdf.drawString(margin + content_w * 0.42 + 4 * mm, y - 13 * mm, nome_treino[:22])
    pdf.setFont("Helvetica-Bold", 9)
    pdf.drawString(margin + content_w * 0.72 + 4 * mm, y - 13 * mm, grupo[:22])

    y -= 27 * mm


    pdf.setFillColor(black)
    pdf.rect(margin, y - 8 * mm, content_w, 8 * mm, fill=1, stroke=0)
    pdf.setFillColor(HexColor("#ffffff"))
    pdf.setFont("Helvetica-Bold", 8.5)
    cols = [0, 0.04, 0.32, 0.52, 0.68, 0.84]
    headers = ["#", "Exercício", "Execução", "Carga", "Descanso", "Dias"]
    for i, (cx, hdr) in enumerate(zip(cols, headers)):
        pdf.drawString(margin + content_w * cx + 3 * mm, y - 5.5 * mm, hdr)

    y -= 8 * mm


    pdf.setFont("Helvetica", 9)
    for idx, ex in enumerate(exercicios, start=1):
        imagem_url = str(ex.get("imagem_url") or "").strip()
        video_url = str(ex.get("video_url") or "").strip()
        image_reader = _fetch_image_reader(imagem_url) if imagem_url else None
        row_h = 20 * mm if (image_reader or video_url) else 9 * mm

        if y - row_h < 12 * mm:
            pdf.showPage()
            y = H - 20 * mm
            pdf.setFont("Helvetica", 9)

        if idx % 2 == 0:
            pdf.setFillColor(bg_row)
            pdf.rect(margin, y - row_h, content_w, row_h, fill=1, stroke=0)

        pdf.setFillColor(black)
        nome_ex = str(ex.get("nome") or f"Exercício {idx}")[:28]
        execucao_ex = str(ex.get("prescricao") or _exercise_prescription(ex) or "-")[:16]
        carga_ex = str(ex.get("carga") or "-")[:10]
        descanso_ex = str(ex.get("descanso") or "-")[:10]
        dias_ex_lista = ex.get("dias_semana") or []
        dias_ex = ",".join(DIAS_SEMANA_LABELS[d][:3] for d in dias_ex_lista) if dias_ex_lista else "Todos"
        pdf.setFont("Helvetica-Bold", 8.5)
        pdf.drawString(margin + content_w * cols[0] + 3 * mm, y - 6 * mm, str(idx))
        pdf.setFont("Helvetica", 9)
        pdf.drawString(margin + content_w * cols[1] + 3 * mm, y - 6 * mm, nome_ex)
        pdf.drawString(margin + content_w * cols[2] + 3 * mm, y - 6 * mm, execucao_ex)
        pdf.drawString(margin + content_w * cols[3] + 3 * mm, y - 6 * mm, carga_ex)
        pdf.drawString(margin + content_w * cols[4] + 3 * mm, y - 6 * mm, descanso_ex)
        pdf.setFont("Helvetica", 7.5)
        pdf.drawString(margin + content_w * cols[5] + 3 * mm, y - 6 * mm, dias_ex[:16])
        pdf.setFont("Helvetica", 9)

        if image_reader or video_url:
            try:
                base_x = margin + content_w * cols[1] + 3 * mm
                base_y = y - row_h + 2 * mm
                link_x = base_x

                if image_reader:
                    thumb_h = 9 * mm
                    iw, ih = image_reader.getSize()
                    draw_h = thumb_h
                    draw_w = min(iw * (thumb_h / ih), 14 * mm) if ih else thumb_h
                    pdf.drawImage(image_reader, base_x, base_y, width=draw_w, height=draw_h, mask="auto")
                    link_x = base_x + draw_w + 3 * mm

                pdf.setFont("Helvetica-Bold", 7.5)
                link_y = base_y + (6 * mm if (image_reader and video_url) else 3 * mm)
                if imagem_url:
                    label = "Ver imagem"
                    pdf.setFillColor(orange)
                    pdf.drawString(link_x, link_y, label)
                    label_w = pdf.stringWidth(label, "Helvetica-Bold", 7.5)
                    pdf.linkURL(imagem_url, (link_x, link_y - 1 * mm, link_x + label_w, link_y + 3 * mm), relative=0)
                    link_y -= 4.5 * mm
                if video_url:
                    label = "Ver vídeo"
                    pdf.setFillColor(orange)
                    pdf.drawString(link_x, link_y, label)
                    label_w = pdf.stringWidth(label, "Helvetica-Bold", 7.5)
                    pdf.linkURL(video_url, (link_x, link_y - 1 * mm, link_x + label_w, link_y + 3 * mm), relative=0)

                pdf.setFillColor(black)
                pdf.setFont("Helvetica", 9)
            except Exception:
                app.logger.warning("Nao foi possivel desenhar imagem/link do exercicio no PDF: %s", imagem_url or video_url)


        pdf.setStrokeColor(border)
        pdf.setLineWidth(0.3)
        pdf.line(margin, y - row_h, margin + content_w, y - row_h)
        y -= row_h

    if not exercicios:
        pdf.setFillColor(muted)
        pdf.setFont("Helvetica", 9)
        pdf.drawString(margin + 4 * mm, y - 8 * mm, "Nenhum exercício cadastrado neste treino.")
        y -= 12 * mm


    if observacoes:
        y -= 6 * mm
        if y < 40 * mm:
            pdf.showPage()
            y = H - 20 * mm
        pdf.setFillColor(black)
        pdf.setFont("Helvetica-Bold", 9)
        pdf.drawString(margin, y, "Observações:")
        y -= 5 * mm
        pdf.setFont("Helvetica", 8.5)
        pdf.setFillColor(muted)
        for line in observacoes.splitlines()[:10]:
            pdf.drawString(margin + 3 * mm, y, line[:90])
            y -= 4.5 * mm


    pdf.setFillColor(muted)
    pdf.setFont("Helvetica", 7.5)
    pdf.drawCentredString(W / 2, 12 * mm, f"{BRAND_NAME}  •  Planilha gerada em {_dt.now().strftime('%d/%m/%Y %H:%M')}")
    if atualizado:
        pdf.drawCentredString(W / 2, 8 * mm, f"Última atualização do treino: {atualizado}")

    pdf.save()
    buffer.seek(0)
    return buffer


@app.get("/aluno/treino/<treino_id>/pdf")
@login_required
@role_required("Aluno")
def exportar_treino_pdf_aluno(treino_id: str):
    aluno = _current_student_row() or {}
    aluno_id = str(aluno.get("id") or "").strip()
    if not aluno_id:
        flash("Seu perfil nao esta vinculado a um aluno. Fale com seu personal.", "error")
        return redirect(url_for("aluno_meu_treino"))
    treinos = _trainings(aluno_id)
    treino = next((t for t in treinos if str(t.get("id")) == treino_id), None)
    if not treino:
        flash("Treino nao encontrado ou nao pertence ao seu perfil.", "error")
        return redirect(url_for("aluno_meu_treino"))
    try:
        pdf_buffer = _treino_pdf_document(treino)
    except ModuleNotFoundError:
        flash("A biblioteca de PDF ainda nao esta instalada no servidor.", "error")
        return redirect(url_for("aluno_meu_treino"))
    filename = f"meu-treino-{_safe_pdf_filename(treino.get('nome'), fallback='treino')}.pdf"
    return send_file(pdf_buffer, mimetype="application/pdf", as_attachment=True, download_name=filename)


@app.get("/treinos/<treino_id>/pdf")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def exportar_treino_pdf(treino_id: str):
    result = _select_one(TABLE_TREINOS, treino_id)
    if not result["ok"] or not result["data"]:
        flash("Treino nao encontrado.", "error")
        return redirect(url_for("treinos"))
    aluno_id = _first(result["data"], "aluno_id", default=None)
    treinos = _trainings(aluno_id)
    treino = next((t for t in treinos if str(t.get("id")) == treino_id), None)
    if not treino:
        flash("Nao foi possivel montar o PDF deste treino.", "error")
        return redirect(url_for("treinos"))
    try:
        pdf_buffer = _treino_pdf_document(treino)
    except ModuleNotFoundError:
        flash("A biblioteca de PDF ainda nao esta instalada. Rode pip install -r requirements.txt.", "error")
        return redirect(url_for("treinos", aluno_id=aluno_id or ""))
    aluno_slug = _safe_pdf_filename(treino.get("aluno_nome"), fallback="aluno")
    treino_slug = _safe_pdf_filename(treino.get("nome"), fallback="treino")
    filename = f"treino-{aluno_slug}-{treino_slug}.pdf"
    return send_file(pdf_buffer, mimetype="application/pdf", as_attachment=True, download_name=filename)


@app.route("/evolucao", methods=["GET", "POST"])
@app.route("/evolucao.html", methods=["GET", "POST"])
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def evolucao():
    alunos_lista = _students()
    aluno_id = request.values.get("aluno_id", "")
    aluno_ativo = next((item for item in alunos_lista if item["id"] == aluno_id), None)

    historico = _assessments(aluno_ativo["id"]) if aluno_ativo else []
    ultima = historico[0] if historico else {}
    return render_template(
        "evolucao.html",
        alunos=alunos_lista,
        aluno_ativo=aluno_ativo,
        aluno_selecionado=aluno_ativo,
        ultima_avaliacao=ultima,
        resumo_atual=ultima,
        historico_avaliacoes=historico,
        historico=historico,
        peso_atual=ultima.get("peso", "—"),
        gordura_atual=ultima.get("gordura", "—"),
        altura_atual=ultima.get("altura", "—"),
        total_avaliacoes=len(historico),
        resumo_avaliacao=ultima,
        **_personal_context("evolucao"),
    )


@app.route("/observacoes", methods=["GET", "POST"])
@app.route("/observacoes.html", methods=["GET", "POST"])
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def observacoes():
    alunos_lista = _students()
    aluno_id = request.values.get("aluno_id", "")
    aluno_ativo = next((item for item in alunos_lista if item["id"] == aluno_id), None)
    observacao_edicao_id = request.args.get("editar_observacao_id", "")
    observacoes_lista = []
    if aluno_ativo:
        result = _select_all(
            TABLE_OBSERVACOES,
            filters={"aluno_id": aluno_ativo["id"]},
            order="created_at",
            desc=True,
        )
        if result["ok"]:
            observacoes_lista = result["data"]
        elif not result["ok"] and _missing_table_error(result["error"]):
            flash(_observacao_table_error_message(result["error"]), "error")
    if request.method == "POST":
        csrf_error = _require_csrf()
        if csrf_error:
            flash(csrf_error, "error")
            return redirect(url_for("observacoes", aluno_id=aluno_id))
        post_aluno_id = request.form.get("aluno_id", "")
        if not _owned_student_or_none(post_aluno_id):
            flash("Aluno nao encontrado.", "error")
            return redirect(url_for("observacoes"))
        payload = {
            "aluno_id": post_aluno_id,
            "foco_treino": request.form.get("foco_treino"),
            "observacao": request.form.get("observacao_transcrita") or request.form.get("observacao"),
            "observacao_transcrita": request.form.get("observacao_transcrita") or request.form.get("observacao"),
            "proximo_ajuste": request.form.get("proximo_ajuste"),
            "updated_at": datetime.utcnow().isoformat(),
        }
        result = _insert(TABLE_OBSERVACOES, payload)
        flash("Observacao salva com sucesso." if result["ok"] else _observacao_table_error_message(result["error"]), "success" if result["ok"] else "error")
        return redirect(url_for("observacoes", aluno_id=request.form.get("aluno_id", "")))

    historico_observacoes = [
        {
            **item,
            "data": _fmt_date(_first(item, "created_at", "updated_at")),
            "hora": _fmt_datetime(_first(item, "created_at", "updated_at"))[-5:] if _first(item, "created_at", "updated_at") else "",
            "aluno_nome": aluno_ativo["nome"] if aluno_ativo else "Aluno",
            "observacao_transcrita": _first(item, "observacao_transcrita", "observacao", default=""),
        }
        for item in observacoes_lista
    ]
    observacao_edicao = next(
        (item for item in historico_observacoes if str(item.get("id", "")) == str(observacao_edicao_id)),
        {},
    )

    return render_template(
        "observacoes.html",
        alunos=alunos_lista,
        aluno_ativo=aluno_ativo,
        observacao=historico_observacoes[0] if historico_observacoes else {},
        observacao_edicao=observacao_edicao,
        historico=historico_observacoes,
        aluno_id_selecionado=aluno_ativo["id"] if aluno_ativo else "",
        form={
            "foco_treino": "",
            "observacao_transcrita": "",
            "proximo_ajuste": "",
        },
        salvar_observacao_url=url_for("observacoes"),
        editar_observacao_url_base="/observacoes/editar",
        excluir_observacao_url_base="/observacoes/excluir",
        csrf_form_token=_csrf_token,
        **_personal_context("observacoes"),
    )


@app.post("/observacoes/editar/<observacao_id>")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def editar_observacao(observacao_id: str):
    csrf_error = _require_csrf()
    aluno_id = request.form.get("aluno_id", "")
    if csrf_error:
        flash(csrf_error, "error")
        return redirect(url_for("observacoes", aluno_id=aluno_id, editar_observacao_id=observacao_id))
    if not _owned_student_or_none(aluno_id) or not _record_for_owned_student_or_none(TABLE_OBSERVACOES, observacao_id):
        flash("Observacao nao encontrada.", "error")
        return redirect(url_for("observacoes"))
    texto = request.form.get("observacao_transcrita") or request.form.get("observacao")
    payload = {
        "aluno_id": aluno_id,
        "foco_treino": request.form.get("foco_treino"),
        "observacao": texto,
        "observacao_transcrita": texto,
        "proximo_ajuste": request.form.get("proximo_ajuste"),
        "updated_at": datetime.utcnow().isoformat(),
    }
    result = _update(TABLE_OBSERVACOES, observacao_id, payload)
    flash("Observacao atualizada com sucesso." if result["ok"] else _observacao_table_error_message(result["error"]), "success" if result["ok"] else "error")
    return redirect(url_for("observacoes", aluno_id=aluno_id))


@app.post("/observacoes/excluir/<observacao_id>")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def excluir_observacao(observacao_id: str):
    csrf_error = _require_csrf()
    aluno_id = request.form.get("aluno_id", "")
    if csrf_error:
        flash(csrf_error, "error")
        return redirect(url_for("observacoes", aluno_id=aluno_id))
    if not _owned_student_or_none(aluno_id) or not _record_for_owned_student_or_none(TABLE_OBSERVACOES, observacao_id):
        flash("Observacao nao encontrada.", "error")
        return redirect(url_for("observacoes"))
    result = _delete(TABLE_OBSERVACOES, observacao_id)
    flash("Observacao excluida com sucesso." if result["ok"] else _observacao_table_error_message(result["error"]), "success" if result["ok"] else "error")
    return redirect(url_for("observacoes", aluno_id=aluno_id))


@app.route("/anamnese/salvar", methods=["GET", "POST"])
@app.route("/anamnese/salvar/", methods=["GET", "POST"])
@app.route("/anamnese", methods=["GET", "POST"])
@app.route("/anamnese.html", methods=["GET", "POST"])
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def anamnese():
    if request.method == "GET" and request.path.rstrip("/") == "/anamnese/salvar":
        return redirect(url_for("anamnese", aluno_id=request.args.get("aluno_id", "")))
    alunos_lista = _students()
    aluno_id = request.values.get("aluno_id", "")
    aluno_ativo = next((item for item in alunos_lista if item["id"] == aluno_id), None)
    anamnese_atual = {}
    if aluno_ativo:
        result = _select_first_by(TABLE_ANAMNESES, "aluno_id", aluno_ativo["id"])
        if result["ok"] and result["data"]:
            anamnese_atual = result["data"]
    if request.method == "POST":
        csrf_error = _require_csrf()
        if csrf_error:
            flash(csrf_error, "error")
            return redirect(url_for("anamnese", aluno_id=request.form.get("aluno_id", "")))
        post_aluno_id = request.form.get("aluno_id", "")
        if not _owned_student_or_none(post_aluno_id):
            flash("Aluno nao encontrado.", "error")
            return redirect(url_for("anamnese"))
        anamnese_id = request.form.get("anamnese_id")
        if anamnese_id and not _record_for_owned_student_or_none(TABLE_ANAMNESES, anamnese_id):
            flash("Anamnese nao encontrada.", "error")
            return redirect(url_for("anamnese", aluno_id=post_aluno_id))
        payload = {
            "aluno_id": post_aluno_id,
            "historico_medico": request.form.get("historico_medico"),
            "restricoes_fisicas": request.form.get("restricoes_fisicas"),
            "lesoes": request.form.get("lesoes"),
            "atividade_fisica_anterior": request.form.get("atividade_fisica_anterior"),
            "objetivos": request.form.get("objetivos"),
            "observacoes": request.form.get("observacoes"),
            "updated_at": datetime.utcnow().isoformat(),
        }
        if anamnese_id:
            result = _update(TABLE_ANAMNESES, anamnese_id, payload)
        else:
            result = _insert(TABLE_ANAMNESES, payload)
        flash("Anamnese salva com sucesso." if result["ok"] else _anamnese_table_error_message(result["error"]), "success" if result["ok"] else "error")
        return redirect(url_for("anamnese", aluno_id=request.form.get("aluno_id", "")))

    return render_template(
        "anamnese.html",
        alunos=alunos_lista,
        aluno_ativo=aluno_ativo,
        anamnese=anamnese_atual,
        google_drive=_google_drive_context(aluno_ativo),
        buscar_anamnese_url=url_for("anamnese"),
        salvar_anamnese_url="/anamnese/salvar",
        csrf_form_token=_csrf_token,
        **_personal_context("anamnese"),
    )


@app.get("/anamnese/buscar")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def buscar_anamnese_redirect():
    return redirect(url_for("anamnese", aluno_id=request.args.get("aluno_id", "")))


@app.post("/anamnese/arquivos/<aluno_id>/upload")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def upload_arquivo_anamnese(aluno_id: str):
    csrf_error = _require_csrf()
    if csrf_error:
        flash(csrf_error, "error")
        return redirect(url_for("anamnese", aluno_id=aluno_id) + "#arquivos-aluno")

    aluno = next((item for item in _students() if str(item.get("id")) == str(aluno_id)), None)
    if not aluno:
        flash("Aluno nao encontrado para anexar arquivos.", "error")
        return redirect(url_for("anamnese") + "#arquivos-aluno")

    arquivo = request.files.get("arquivo")
    if not arquivo or not arquivo.filename:
        flash("Selecione um arquivo antes de enviar.", "error")
        return redirect(url_for("anamnese", aluno_id=aluno_id) + "#arquivos-aluno")

    _ALLOWED_ANAMNESE_EXTENSIONS = {
        ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".csv",
        ".jpg", ".jpeg", ".png", ".gif", ".webp", ".heic", ".heif",
        ".txt", ".rtf", ".odt", ".ods",
    }
    ext = Path(arquivo.filename).suffix.lower()
    if ext not in _ALLOWED_ANAMNESE_EXTENSIONS:
        flash(f"Tipo de arquivo nao permitido ({ext or 'sem extensao'}). Envie PDF, imagem ou documento Office.", "error")
        return redirect(url_for("anamnese", aluno_id=aluno_id) + "#arquivos-aluno")

    drive = _drive_service_from_current_user()
    if not drive["service"]:
        flash(drive["error"] or "Google Drive nao disponivel. Faca login com Google.", "error")
        return redirect(url_for("anamnese", aluno_id=aluno_id) + "#arquivos-aluno")

    filename = secure_filename(arquivo.filename) or "arquivo"
    try:
        folder_id = _drive_student_folder_id(drive["service"], aluno)
        payload = BytesIO(arquivo.read())
        media = MediaIoBaseUpload(
            payload,
            mimetype=arquivo.mimetype or "application/octet-stream",
            resumable=False,
        )
        uploaded = drive["service"].files().create(
            body={"name": filename, "parents": [folder_id]},
            media_body=media,
            fields="id, name, mimeType, createdTime, modifiedTime, webViewLink, webContentLink",
        ).execute()
        _upsert_cached_drive_file(folder_id, uploaded)
        flash("Arquivo enviado com sucesso.", "success")
    except HttpError as exc:
        flash(f"Falha ao enviar arquivo para o Google Drive: {exc}", "error")
    except Exception as exc:
        app.logger.exception("Erro ao enviar arquivo de anamnese para o Google Drive")
        flash(f"Nao foi possivel enviar o arquivo: {exc}", "error")

    return redirect(url_for("anamnese", aluno_id=aluno_id, atualizar_drive=1))


@app.get("/anamnese/arquivos/<file_id>/download")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def baixar_arquivo_anamnese(file_id: str):
    return _send_drive_file_download(file_id, url_for("anamnese") + "#arquivos-aluno")


@app.post("/anamnese/arquivos/<aluno_id>/<file_id>/excluir")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def excluir_arquivo_anamnese(aluno_id: str, file_id: str):
    csrf_error = _require_csrf()
    if csrf_error:
        flash(csrf_error, "error")
        return redirect(url_for("anamnese", aluno_id=aluno_id) + "#lista-arquivos-aluno")
    if not _owned_student_or_none(aluno_id):
        flash("Aluno nao encontrado.", "error")
        return redirect(url_for("anamnese") + "#arquivos-aluno")
    result = _trash_drive_file(file_id)
    flash(
        result.get("message") or result.get("error") or "Nao foi possivel excluir o arquivo.",
        "success" if result["ok"] else "error",
    )
    return redirect(url_for("anamnese", aluno_id=aluno_id, atualizar_drive=1))


@app.get("/admin/migrar-drive")
@login_required
@role_required("Personal Trainer", "Admin")
def migrar_drive():
\
\
\
\

    drive = _drive_service_from_current_user()
    if not drive["service"]:
        flash(drive.get("error") or "Google Drive nao conectado. Faca login com Google primeiro.", "error")
        return redirect(url_for("anamnese"))

    alunos = _students()
    if not alunos:
        flash("Nenhum aluno cadastrado para migrar.", "error")
        return redirect(url_for("anamnese"))

    try:
        resultado = _migrar_pastas_drive_para_id(drive["service"], alunos)
    except Exception as exc:
        app.logger.exception("Erro na migracao do Drive")
        flash(f"Erro durante a migracao: {exc}", "error")
        return redirect(url_for("anamnese"))

    total_movidos = sum(r.get("arquivos_movidos", 0) for r in resultado.get("resultados", []))
    com_erro = [r for r in resultado.get("resultados", []) if r.get("erros")]

    if com_erro:
        flash(
            f"Migracao concluida com alertas: {total_movidos} arquivo(s) movido(s). "
            f"{len(com_erro)} aluno(s) com erro — verifique os logs.",
            "error",
        )
    else:
        flash(
            f"Migracao concluida! {total_movidos} arquivo(s) movido(s) para pastas nomeadas pelo ID. "
            "As pastas antigas (ON LINE, INATIVOS, ATIVOS) podem ser excluidas manualmente no Drive.",
            "success",
        )
    return redirect(url_for("anamnese"))


@app.get("/admin/diagnostico-drive")
@login_required
@role_required("Personal Trainer", "Admin")
def diagnostico_drive():
\
\
\
\

    import json as _json
    report: Dict[str, Any] = {"usuario": _session_user().get("email", ""), "etapas": []}

    drive = _drive_service_from_current_user()
    if not drive["service"]:
        report["erro"] = drive.get("error", "Drive nao disponivel")
        return app.response_class(
            response=_json.dumps(report, ensure_ascii=False, indent=2),
            mimetype="application/json",
        )

    svc = drive["service"]
    report["can_upload"] = drive.get("can_upload", False)


    root_id = _drive_root_folder_id(svc)
    report["etapas"].append({"passo": "root_folder", "id": root_id,
                              "nome_config": GOOGLE_DRIVE_ROOT_FOLDER_NAME})


    grupos_encontrados: Dict[str, str] = {}
    for grupo in ["ON LINE", "INATIVOS", "ATIVOS"]:
        gid = (
            _drive_find_folder(svc, grupo, root_id)
            or _drive_find_folder(svc, grupo, "root")
            or _drive_find_folder(svc, grupo)
        )
        grupos_encontrados[grupo] = gid


        subpastas = []
        if gid:
            try:
                resp = svc.files().list(
                    q=f"mimeType = '{GOOGLE_DRIVE_FOLDER_MIME}' and trashed = false and '{_drive_query_text(gid)}' in parents",
                    spaces="drive", fields="files(id, name)", pageSize=50,
                    supportsAllDrives=True, includeItemsFromAllDrives=True,
                ).execute()
                subpastas = [f["name"] for f in resp.get("files", [])]
            except Exception as exc:
                subpastas = [f"ERRO: {exc}"]

        report["etapas"].append({
            "passo": "grupo",
            "nome": grupo,
            "id": gid or "NÃO ENCONTRADO",
            "subpastas_no_drive": subpastas,
        })


    alunos = _students()
    alunos_report = []
    for aluno in alunos[:20]:
        aluno_id = str(_first(aluno, "id", default=""))
        nome = _first(aluno, "nome", default="")
        pasta_encontrada = ""
        metodo = ""


        uuid_f = _drive_find_folder(svc, aluno_id, root_id)
        if uuid_f:
            pasta_encontrada, metodo = uuid_f, "uuid"
        else:

            for grupo, gid in grupos_encontrados.items():
                if not gid:
                    continue
                f = _drive_find_folder_fuzzy(svc, nome, gid)
                if f:
                    pasta_encontrada, metodo = f, f"legado-{grupo}"
                    break

            if not pasta_encontrada:
                gf = _drive_find_student_folder_global(svc, nome)
                if gf:
                    pasta_encontrada, metodo = gf, "global"


        qtd_arquivos = 0
        if pasta_encontrada:
            try:
                resp = svc.files().list(
                    q=f"'{_drive_query_text(pasta_encontrada)}' in parents and trashed = false",
                    spaces="drive", fields="files(id)", pageSize=50,
                    supportsAllDrives=True, includeItemsFromAllDrives=True,
                ).execute()
                qtd_arquivos = len(resp.get("files", []))
            except Exception:
                pass

        alunos_report.append({
            "nome": nome,
            "id": aluno_id,
            "pasta_id": pasta_encontrada or "NÃO ENCONTRADA",
            "metodo": metodo or "nenhum",
            "arquivos": qtd_arquivos,
        })

    report["alunos"] = alunos_report
    report["total_alunos_verificados"] = len(alunos_report)
    report["alunos_com_pasta"] = sum(1 for a in alunos_report if "NÃO" not in a["pasta_id"])
    report["alunos_sem_pasta"] = sum(1 for a in alunos_report if "NÃO" in a["pasta_id"])

    from flask import Response
    return Response(
        _json.dumps(report, ensure_ascii=False, indent=2),
        mimetype="application/json",
    )


@app.route("/exercicios", methods=["GET"])
@app.route("/exercicios.html", methods=["GET"])
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def exercicios():
    exercicio_edicao_id = request.args.get("editar_exercicio_id", "")
    busca = request.args.get("busca", "")
    exercicios_lista = sorted(_exercises(busca), key=lambda ex: _normalize_user_text(ex.get("nome") or ""))
    exercicio_edicao = next((item for item in _exercises() if item["id"] == exercicio_edicao_id), {})
    return render_template(
        "exercicios.html",
        exercicios=exercicios_lista,
        busca=busca,
        total_exercicios=len(exercicios_lista),
        exercicio_edicao=exercicio_edicao,
        modal_titulo="Editar exercicio" if exercicio_edicao else "Novo exercicio",
        salvar_exercicio_url=url_for("salvar_exercicio"),
        editar_exercicio_url_base="/exercicios/editar",
        excluir_exercicio_url_base="/exercicios/excluir",
        csrf_form_token=_csrf_token,
        **_personal_context("exercicios"),
    )


@app.get("/exercicios/editar")
@app.get("/exercicios/editar/")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def abrir_edicao_exercicio_sem_id():
    return redirect(url_for("exercicios"))


@app.get("/exercicios/editar/<exercicio_id>")
@app.get("/exercicios/editar/<exercicio_id>/")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def abrir_edicao_exercicio(exercicio_id: str):
    return redirect(url_for("exercicios", editar_exercicio_id=exercicio_id) + "#novo-exercicio-modal")


@app.route("/exercicios/upload-imagem", methods=["GET", "POST"])
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def upload_imagem_exercicio_redirect():
    flash("Upload de imagem ainda nao esta ativo. Use URL de video ou imagem por enquanto.", "info")
    return redirect(url_for("exercicios"))


@app.post("/exercicios/salvar")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def salvar_exercicio():
    csrf_error = _require_csrf()
    if csrf_error:
        flash(csrf_error, "error")
        return redirect(url_for("exercicios"))
    exercicio_id = request.form.get("exercicio_id", "")
    grupo_muscular_id = _get_or_create_muscle_group_id(request.form.get("grupo_muscular"))
    payload = {
        "nome": request.form.get("nome"),
        "grupo_muscular_id": grupo_muscular_id,
        "descricao": request.form.get("descricao"),
        "link_execucao": request.form.get("video_url"),
        "imagem_url": _normalizar_imagem_url(request.form.get("imagem_url")),
    }
    if exercicio_id:


        result = _update(TABLE_EXERCICIOS, exercicio_id, payload)
    else:


        criador = _current_personal_id()
        if criador:
            payload["criado_por"] = criador
        result = _insert(TABLE_EXERCICIOS, payload)
        if not result["ok"] and _missing_column_error(result["error"], "criado_por"):

            payload.pop("criado_por", None)
            result = _insert(TABLE_EXERCICIOS, payload)
    flash("Exercicio salvo com sucesso." if result["ok"] else (result["error"] or "Nao foi possivel salvar o exercicio."), "success" if result["ok"] else "error")
    return redirect(url_for("exercicios"))


@app.post("/exercicios/excluir/<exercicio_id>")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def excluir_exercicio(exercicio_id: str):
    csrf_error = _require_csrf()
    if csrf_error:
        flash(csrf_error, "error")
        return redirect(url_for("exercicios"))

    encontrado = _select_one(TABLE_EXERCICIOS, exercicio_id)
    exercicio = encontrado["data"] if encontrado["ok"] else None
    if not exercicio:
        flash("Exercicio nao encontrado.", "error")
        return redirect(url_for("exercicios"))


    if not _exercise_deletable_by_current_user(exercicio):
        flash(
            "Este exercicio foi criado por outro profissional. Voce pode edita-lo, mas so quem criou pode excluir.",
            "error",
        )
        return redirect(url_for("exercicios"))

    result = _delete(TABLE_EXERCICIOS, exercicio_id)
    flash("Exercicio excluido com sucesso." if result["ok"] else (result["error"] or "Nao foi possivel excluir o exercicio."), "success" if result["ok"] else "error")
    return redirect(url_for("exercicios"))


@app.route("/mensagens", methods=["GET"])
@app.route("/mensagens.html", methods=["GET"])
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def mensagens():
    contact_id = request.args.get("contato_id", "")
    busca = request.args.get("busca", "").strip()
    context = _messages_for_personal(contact_id, busca)
    return render_template(
        "mensagens.html",
        enviar_mensagem_url=url_for("enviar_mensagem"),
        canal_mensagem="painel",
        **context,
        **_personal_context("mensagens"),
    )


@app.post("/mensagens/enviar")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def enviar_mensagem():
    csrf_error = _require_csrf()
    if csrf_error:
        flash(csrf_error, "error")
        return redirect(url_for("mensagens"))


    aluno_id = _to_uuid_or_none(request.form.get("contato_id"))
    if not aluno_id or not _owned_student_or_none(aluno_id):
        flash("Aluno nao encontrado.", "error")
        return redirect(url_for("mensagens"))
    payload = {
        "contato_id": aluno_id,
        "profissional_id": _to_uuid_or_none(_current_personal_id()),
        "aluno_id": aluno_id,
        "texto": request.form.get("mensagem"),
        "autor": "Personal",
        "autor_nome": _session_user()["nome"] or "Personal",
        "canal": request.form.get("canal"),
        "created_at": _agora_local().isoformat(),
    }
    result = _insert(TABLE_MENSAGENS, payload)
    if result["ok"]:
        aluno = next((item for item in _students() if str(item.get("id", "")) == str(aluno_id or "")), {})
        _notify_new_message_safely({**aluno, "tipo_conta": "Aluno"} if aluno else {}, payload["autor_nome"], "personal")
    flash("Mensagem enviada." if result["ok"] else _message_table_error_message(result["error"]), "success" if result["ok"] else "error")
    return redirect(url_for("mensagens", contato_id=request.form.get("contato_id", "")))


@app.post("/mensagens/<mensagem_id>/excluir")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def excluir_mensagem(mensagem_id: str):
    csrf_error = _require_csrf()
    contato_id = request.form.get("contato_id", "")
    if csrf_error:
        flash(csrf_error, "error")
        return redirect(url_for("mensagens", contato_id=contato_id))


    resultado = _select_one(TABLE_MENSAGENS, mensagem_id)
    row = resultado["data"] if resultado["ok"] else None
    aluno_da_conversa = str(_first(row or {}, "aluno_id", "contato_id", default="")).strip()
    if not row or not aluno_da_conversa or not _owned_student_or_none(aluno_da_conversa):
        flash("Mensagem nao encontrada.", "error")
    elif str(_first(row, "autor", default="")).strip().lower() != "personal":
        flash("Voce so pode excluir mensagens enviadas por voce.", "error")
    else:
        result = _delete(TABLE_MENSAGENS, mensagem_id)
        flash("Mensagem excluida." if result["ok"] else (result["error"] or "Nao foi possivel excluir a mensagem."), "success" if result["ok"] else "error")
    return redirect(url_for("mensagens", contato_id=contato_id))


@app.route("/mensagens/atualizar", methods=["GET", "POST"])
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def atualizar_mensagens_redirect():
    return redirect(url_for("mensagens", contato_id=request.values.get("contato_id", "")))


@app.route("/mensagens/upload", methods=["GET", "POST"])
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def upload_mensagem_redirect():
    flash("Upload de arquivo em mensagens ainda nao esta ativo.", "info")
    return redirect(url_for("mensagens", contato_id=request.values.get("contato_id", "")))


@app.route("/financeiro", methods=["GET"])
@app.route("/financeiro.html", methods=["GET"])
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def financeiro():
    pagamentos = _payment_rows()
    planos = _plans()
    alunos = _students()
    busca_aluno = request.args.get("busca_aluno", "").strip()
    filtro_status_raw = request.args.get("status_pagamento", "").strip()
    try:
        dias_alerta_renovacao = int(request.args.get("dias_alerta_renovacao", FINANCEIRO_RENEWAL_ALERT_DAYS))
    except (TypeError, ValueError):
        dias_alerta_renovacao = FINANCEIRO_RENEWAL_ALERT_DAYS
    dias_alerta_renovacao = max(1, min(dias_alerta_renovacao, 90))
    filtro_status = _slug_status(filtro_status_raw) if filtro_status_raw else ""
    if filtro_status not in {"pendente", "pago", "atrasado"}:
        filtro_status = ""
    extrato_contexto = _financeiro_statement_context(request.args.get("mes_extrato", ""), request.args.get("periodo_extrato", "mensal"))
    mes_selecionado = str(extrato_contexto.get("mes_extrato", "") or "")
    periodo_selecionado = str(extrato_contexto.get("periodo_extrato", "mensal") or "mensal")


    escopo_mes = request.args.get("escopo_mes", "periodo").strip().lower()
    if escopo_mes not in {"periodo", "todos"}:
        escopo_mes = "periodo"
    meses_do_periodo = set(extrato_contexto.get("meses_do_periodo") or [])
    if escopo_mes == "periodo" and meses_do_periodo:
        pagamentos = [item for item in pagamentos if item.get("mes") in meses_do_periodo]

    if busca_aluno:
        termo = _normalize_user_text(busca_aluno)
        pagamentos = [
            pagamento
            for pagamento in pagamentos
            if termo in _normalize_user_text(pagamento.get("aluno_nome", ""))
            or termo in _normalize_user_text(pagamento.get("email", ""))
        ]
    if filtro_status:
        pagamentos = [pagamento for pagamento in pagamentos if pagamento.get("status") == filtro_status]


    status_resumo = {
        "pago": len([item for item in pagamentos if item.get("status") == "pago"]),
        "pendente": len([item for item in pagamentos if item.get("status") == "pendente"]),
        "atrasado": len([item for item in pagamentos if item.get("status") == "atrasado"]),
    }
    total_lancamentos = len(pagamentos)


    try:
        pagina = max(1, int(request.args.get("pagina", 1)))
    except (TypeError, ValueError):
        pagina = 1
    por_pagina = 25
    total_paginas = max(1, (total_lancamentos + por_pagina - 1) // por_pagina)
    pagina = min(pagina, total_paginas)
    pagamentos_pagina = pagamentos[(pagina - 1) * por_pagina : pagina * por_pagina]

    plano_edicao_id = request.args.get("editar_plano_id", "")
    plano_edicao = next((plano for plano in planos if str(plano.get("id")) == str(plano_edicao_id)), {})
    pagamento_edicao_id = request.args.get("editar_pagamento_id", "")
    pagamento_edicao = next((item for item in _payment_rows() if str(item.get("id")) == str(pagamento_edicao_id)), {})

    receita = float(extrato_contexto.get("extrato_selecionado", {}).get("total", 0.0))
    pagamentos_recebidos_periodo = int(extrato_contexto.get("extrato_selecionado", {}).get("quantidade", 0) or 0)


    aulas_concluidas = (
        len(
            [
                aula
                for aula in _schedule_rows()
                if aula.get("status_classe") == "concluido"
                and str(aula.get("inicio_iso", ""))[:7] in meses_do_periodo
            ]
        )
        if meses_do_periodo
        else 0
    )


    alunos_planos = _student_plan_rows(alunos, planos)
    alunos_com_plano = len([linha for linha in alunos_planos if linha.get("planos")])
    financeiro_total = _financeiro_total_received()

    return render_template(
        "financeiro.html",
        pagamentos=pagamentos_pagina,
        total_lancamentos=total_lancamentos,
        pagina_atual=pagina,
        total_paginas=total_paginas,
        escopo_mes=escopo_mes,
        planos=planos,
        alunos=alunos,
        lembretes_whatsapp_url=url_for("lembretes_whatsapp_manual"),
        lembretes_json_url=url_for("financeiro_lembretes_json"),
        alunos_planos=alunos_planos,
        planos_vencendo=_plan_expiration_rows(dias_alerta_renovacao),
        dias_alerta_renovacao=dias_alerta_renovacao,
        opcoes_janela_renovacao=[7, 15, 30],
        filtros_financeiro={"busca_aluno": busca_aluno, "status_pagamento": filtro_status},
        status_pagamento_resumo=status_resumo,
        **extrato_contexto,
        plano_edicao=plano_edicao,
        pagamento_edicao=pagamento_edicao,
        hoje_iso=_hoje_local().isoformat(),


        receita_estimada=_currency(receita),
        receita_titulo="Recebido no periodo",
        receita_descricao=f"{pagamentos_recebidos_periodo} pagamento{'s' if pagamentos_recebidos_periodo != 1 else ''} recebido{'s' if pagamentos_recebidos_periodo != 1 else ''}",
        pagamentos_recebidos_periodo=pagamentos_recebidos_periodo,


        receita_total=_currency(financeiro_total["total"]),
        receita_total_titulo="Total recebido",
        receita_total_descricao=(
            f"{financeiro_total['quantidade']} pagamento"
            f"{'s' if financeiro_total['quantidade'] != 1 else ''} recebido"
            f"{'s' if financeiro_total['quantidade'] != 1 else ''} desde o inicio"
        ),
        total_sessoes=aulas_concluidas,
        sessoes_titulo="Aulas concluidas",
        sessoes_descricao="No periodo selecionado",
        total_planos_ativos=alunos_com_plano,
        planos_titulo="Alunos com plano",
        planos_descricao=f"{len(planos)} plano{'s' if len(planos) != 1 else ''} cadastrado{'s' if len(planos) != 1 else ''}",
        abrir_novo_plano_url=url_for("financeiro") + "#novo-plano",
        alterar_status_pagamento_url_base="/financeiro/pagamentos",
        registrar_pagamento_url=url_for("registrar_pagamento_aluno"),
        gerenciar_plano_url_base="/financeiro/planos",
        criar_plano_url=url_for("criar_plano"),
        csrf_form_token=_csrf_token,
        **_personal_context("financeiro"),
    )


def _financeiro_redirect_args() -> Dict[str, str]:
\
\
\
\
\

    origem = request.form if request.method == "POST" else request.args
    args = {
        "busca_aluno": origem.get("busca_aluno", ""),
        "status_pagamento": origem.get("filtro_status", origem.get("status_pagamento", "")),
        "mes_extrato": origem.get("mes_extrato", ""),
        "periodo_extrato": origem.get("periodo_extrato", "mensal"),
        "dias_alerta_renovacao": origem.get("dias_alerta_renovacao", ""),
        "escopo_mes": origem.get("escopo_mes", ""),
        "pagina": origem.get("pagina", ""),
    }
    return {chave: valor for chave, valor in args.items() if valor}


@app.post("/financeiro/pagamentos/<pagamento_id>/status")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def alterar_status_pagamento(pagamento_id: str):
    csrf_error = _require_csrf()
    if csrf_error:
        flash(csrf_error, "error")
        return redirect(url_for("financeiro", **_financeiro_redirect_args()))

    status = _slug_status(request.form.get("status_pagamento", "pendente"))
    if status not in {"pago", "pendente", "atrasado"}:
        flash("Status invalido.", "error")
        return redirect(url_for("financeiro", **_financeiro_redirect_args()))

    payment_table, existing = _payment_table_for_write(pagamento_id)


    if not existing:
        flash(
            "Esse aluno ainda nao tem lancamento neste periodo. "
            "Use \"Registrar pagamento\" para criar um, informando valor e data.",
            "error",
        )
        return redirect(url_for("financeiro", **_financeiro_redirect_args()))

    existing_aluno_id = str(_first(existing, "aluno_id", default=""))
    if not existing_aluno_id or not _owned_student_or_none(existing_aluno_id):
        flash("Pagamento nao encontrado.", "error")
        return redirect(url_for("financeiro", **_financeiro_redirect_args()))

    now_iso = _agora_local().isoformat()
    payload: Dict[str, Any] = {"status_parcela": _payment_status_db(status), "atualizado_em": now_iso}


    if status == "pago":
        payload["data_recebimento"] = _hoje_local().isoformat()

    result = _update(payment_table, pagamento_id, payload)
    for coluna in ("data_recebimento", "atualizado_em"):
        if not result["ok"] and _missing_column_error(result["error"], coluna):
            payload.pop(coluna, None)
            result = _update(payment_table, pagamento_id, payload)
    if not result["ok"] and _missing_column_error(result["error"], "status_parcela"):
        payload.pop("status_parcela", None)
        payload["status"] = status
        result = _update(payment_table, pagamento_id, payload)

    flash(
        f"Status alterado para {_human_status(status)}." if result["ok"] else (result["error"] or "Nao foi possivel alterar o status."),
        "success" if result["ok"] else "error",
    )
    return redirect(url_for("financeiro", **_financeiro_redirect_args()))


@app.post("/financeiro/pagamentos/<pagamento_id>/editar")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def editar_pagamento(pagamento_id: str):
\
\
\
\
\
\

    csrf_error = _require_csrf()
    if csrf_error:
        flash(csrf_error, "error")
        return redirect(url_for("financeiro", **_financeiro_redirect_args()))

    payment_table, existing = _payment_table_for_write(pagamento_id)
    if not existing:
        flash("Pagamento nao encontrado.", "error")
        return redirect(url_for("financeiro", **_financeiro_redirect_args()))

    aluno_id = str(_first(existing, "aluno_id", default=""))
    aluno = _owned_student_or_none(aluno_id) if aluno_id else None
    if not aluno:
        flash("Pagamento nao encontrado.", "error")
        return redirect(url_for("financeiro", **_financeiro_redirect_args()))

    valor, erro_valor = _money_to_float_strict(request.form.get("valor", ""))
    if erro_valor:
        flash(erro_valor, "error")
        return redirect(url_for("financeiro", **_financeiro_redirect_args()))

    data_pagamento, erro_data = _parse_data_lancamento(request.form.get("data_pagamento", ""))
    if erro_data:
        flash(erro_data, "error")
        return redirect(url_for("financeiro", **_financeiro_redirect_args()))

    status = _slug_status(request.form.get("status_pagamento", "pago"))
    if status not in {"pago", "pendente", "atrasado"}:
        status = "pago"

    payload: Dict[str, Any] = {
        "valor": valor,
        "data_parcela": data_pagamento.isoformat(),
        "status_parcela": _payment_status_db(status),
        "atualizado_em": _agora_local().isoformat(),
    }
    vencimento, erro_venc = _parse_data_lancamento(request.form.get("data_vencimento", ""), obrigatorio=False)
    if erro_venc:
        flash(erro_venc, "error")
        return redirect(url_for("financeiro", **_financeiro_redirect_args()))
    if vencimento:
        payload["data_vencimento"] = vencimento.isoformat()

    result = _update(payment_table, pagamento_id, payload)
    for coluna in ("data_vencimento", "atualizado_em", "data_parcela"):
        if not result["ok"] and _missing_column_error(result["error"], coluna):
            payload.pop(coluna, None)
            result = _update(payment_table, pagamento_id, payload)
    if not result["ok"] and _missing_column_error(result["error"], "status_parcela"):
        payload.pop("status_parcela", None)
        payload["status"] = status
        result = _update(payment_table, pagamento_id, payload)

    flash(
        "Pagamento atualizado." if result["ok"] else (result["error"] or "Nao foi possivel atualizar o pagamento."),
        "success" if result["ok"] else "error",
    )
    args = _financeiro_redirect_args()
    args["mes_extrato"] = data_pagamento.strftime("%Y-%m")
    return redirect(url_for("financeiro", **args))


@app.post("/financeiro/pagamentos/<pagamento_id>/excluir")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def excluir_pagamento(pagamento_id: str):
\
\
\
\
\
\

    csrf_error = _require_csrf()
    if csrf_error:
        flash(csrf_error, "error")
        return redirect(url_for("financeiro", **_financeiro_redirect_args()))

    payment_table, existing = _payment_table_for_write(pagamento_id)
    if not existing:
        flash("Pagamento nao encontrado.", "error")
        return redirect(url_for("financeiro", **_financeiro_redirect_args()))

    aluno_id = str(_first(existing, "aluno_id", default=""))
    if not aluno_id or not _owned_student_or_none(aluno_id):
        flash("Pagamento nao encontrado.", "error")
        return redirect(url_for("financeiro", **_financeiro_redirect_args()))

    result = _delete(payment_table, pagamento_id)
    flash(
        "Lancamento excluido." if result["ok"] else (result["error"] or "Nao foi possivel excluir o lancamento."),
        "success" if result["ok"] else "error",
    )
    return redirect(url_for("financeiro", **_financeiro_redirect_args()))


@app.post("/financeiro/pagamentos/registrar")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def registrar_pagamento_aluno():
\
\
\

    csrf_error = _require_csrf()
    if csrf_error:
        flash(csrf_error, "error")
        return redirect(url_for("financeiro", **_financeiro_redirect_args()))

    aluno_id = request.form.get("aluno_id", "").strip()
    aluno = _owned_student_or_none(aluno_id) if aluno_id else None
    if not aluno:
        flash("Selecione um aluno valido.", "error")
        return redirect(url_for("financeiro", **_financeiro_redirect_args()))

    data_pagamento, erro_data = _parse_data_lancamento(request.form.get("data_pagamento", ""))
    if erro_data:
        flash(erro_data, "error")
        return redirect(url_for("financeiro", **_financeiro_redirect_args()))

    status = _slug_status(request.form.get("status_pagamento", "pago"))
    if status not in {"pago", "pendente", "atrasado"}:
        status = "pago"


    valor_bruto = request.form.get("valor", "").strip()
    if not valor_bruto:
        planos_do_aluno = next(
            (linha["planos"] for linha in _student_plan_rows([aluno], _plans()) if str(linha.get("id", "")) == aluno_id),
            [],
        )
        preco_plano = _plan_price(planos_do_aluno[0]) if planos_do_aluno else 0.0
        if preco_plano <= 0:
            flash(
                "Informe o valor: este aluno nao tem plano com preco cadastrado, "
                "entao nao ha de onde puxar o valor automaticamente.",
                "error",
            )
            return redirect(url_for("financeiro", **_financeiro_redirect_args()))
        valor = round(preco_plano, 2)
    else:
        valor, erro_valor = _money_to_float_strict(valor_bruto)
        if erro_valor:
            flash(erro_valor, "error")
            return redirect(url_for("financeiro", **_financeiro_redirect_args()))

    payment_table, linhas_existentes = _payment_rows_from_table()


    if not request.form.get("confirmar_duplicado"):
        duplicado = next(
            (
                linha
                for linha in linhas_existentes
                if str(_first(linha, "aluno_id", default="")) == aluno_id
                and _parse_date_value(_first(linha, "data_parcela", "data_recebimento", default="")) == data_pagamento
            ),
            None,
        )
        if duplicado:
            flash(
                f"Ja existe um lancamento de {aluno.get('nome', 'este aluno')} em "
                f"{_fmt_date(data_pagamento.isoformat())}. Se for mesmo outro pagamento, "
                "marque \"Lancar mesmo assim\" e envie de novo.",
                "error",
            )
            args = _financeiro_redirect_args()
            args["mes_extrato"] = data_pagamento.strftime("%Y-%m")
            return redirect(url_for("financeiro", **args))

    vencimento, _ = _parse_data_lancamento(request.form.get("data_vencimento", ""), obrigatorio=False)
    result = _insert_payment_status_row(
        payment_table,
        status,
        aluno_id,
        aluno,
        valor,
        data_parcela=data_pagamento.isoformat(),
        data_vencimento=(vencimento or data_pagamento).isoformat(),
    )
    flash(
        f"Pagamento de {_currency(valor)} em {_fmt_date(data_pagamento.isoformat())} registrado."
        if result["ok"]
        else (result["error"] or "Nao foi possivel registrar o pagamento."),
        "success" if result["ok"] else "error",
    )
    args = _financeiro_redirect_args()
    args["mes_extrato"] = data_pagamento.strftime("%Y-%m")
    return redirect(url_for("financeiro", **args))


@app.post("/financeiro/pagamentos/<pagamento_id>/mensagem-status")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def enviar_mensagem_status_pagamento(pagamento_id: str):
    csrf_error = _require_csrf()
    if csrf_error:
        flash(csrf_error, "error")
        return redirect(url_for("financeiro", busca_aluno=request.form.get("busca_aluno", ""), status_pagamento=request.form.get("filtro_status", ""), mes_extrato=request.form.get("mes_extrato", ""), periodo_extrato=request.form.get("periodo_extrato", "mensal")))

    status = _slug_status(request.form.get("status_pagamento", "pendente"))
    if status not in FINANCEIRO_STATUS_MESSAGES:
        status = "pendente"

    aluno_id = request.form.get("aluno_id") or pagamento_id
    aluno = _owned_student_or_none(str(aluno_id)) if aluno_id else None
    if not aluno:
        flash("Aluno nao encontrado para enviar a mensagem.", "error")
        return redirect(url_for("financeiro", **_financeiro_redirect_args()))

    lancamento = next((item for item in _payment_rows() if str(item.get("id", "")) == str(pagamento_id)), {})


    campos_mensagem = {
        "nome": str(aluno.get("nome", "")).split(" ")[0],
        "valor": lancamento.get("valor_formatado", ""),
        "vencimento": lancamento.get("vencimento", ""),
        "plano": lancamento.get("plano_resumo", ""),
    }
    modelo_personalizado = _lembrete_mensalidade_personalizado() if status in ("pendente", "atrasado") else ""
    if modelo_personalizado:


        texto = _aplicar_template_lembrete(modelo_personalizado, **campos_mensagem)
    else:
        texto = _formatar_mensagem_financeira(FINANCEIRO_STATUS_MESSAGES[status], **campos_mensagem)

    user = _session_user()
    payload = {
        "contato_id": aluno.get("id"),
        "profissional_id": user["id"],
        "aluno_id": aluno.get("id"),
        "texto": texto,
        "autor": "Personal",
        "autor_nome": user["nome"] or "Personal",
        "canal": "financeiro",
        "created_at": _agora_local().isoformat(),
    }
    result = _insert(TABLE_MENSAGENS, payload)
    if result["ok"]:
        _notify_new_message_safely({**aluno, "tipo_conta": "Aluno"}, payload["autor_nome"], "financeiro-status")
    flash("Mensagem enviada para o aluno." if result["ok"] else _message_table_error_message(result["error"]), "success" if result["ok"] else "error")
    return redirect(url_for("financeiro", **_financeiro_redirect_args()))


@app.post("/financeiro/alunos/<aluno_id>/mensagem-renovacao")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def enviar_mensagem_renovacao_plano(aluno_id: str):
    csrf_error = _require_csrf()
    if csrf_error:
        flash(csrf_error, "error")
        return redirect(url_for("financeiro", dias_alerta_renovacao=request.form.get("dias_alerta_renovacao", "")))

    aluno = _owned_student_or_none(str(aluno_id)) if aluno_id else None
    if not aluno:
        flash("Aluno nao encontrado para enviar a mensagem.", "error")
        return redirect(url_for("financeiro", **_financeiro_redirect_args()))

    vencimento = next(
        (item for item in _plan_expiration_rows(90) if str(item.get("aluno_id", "")) == str(aluno_id)),
        {},
    )
    texto = _formatar_mensagem_financeira(
        FINANCEIRO_RENEWAL_MESSAGE,
        nome=str(aluno.get("nome", "")).split(" ")[0],
        vencimento=vencimento.get("data_vencimento", ""),
        plano=vencimento.get("plano_nome", ""),
        valor=vencimento.get("plano_valor", ""),
    )

    user = _session_user()
    payload = {
        "contato_id": aluno.get("id"),
        "profissional_id": user["id"],
        "aluno_id": aluno.get("id"),
        "texto": texto,
        "autor": "Personal",
        "autor_nome": user["nome"] or "Personal",
        "canal": "financeiro",
        "created_at": _agora_local().isoformat(),
    }
    result = _insert(TABLE_MENSAGENS, payload)
    if result["ok"]:
        _notify_new_message_safely({**aluno, "tipo_conta": "Aluno"}, payload["autor_nome"], "financeiro-renovacao")
    flash("Mensagem de renovacao enviada para o aluno." if result["ok"] else _message_table_error_message(result["error"]), "success" if result["ok"] else "error")
    return redirect(url_for("financeiro", **_financeiro_redirect_args()))


@app.post("/financeiro/planos")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def criar_plano():
    csrf_error = _require_csrf()
    if csrf_error:
        flash(csrf_error, "error")
        return redirect(url_for("financeiro"))


    preco, erro_preco = _money_to_float_strict(request.form.get("preco", ""))
    if erro_preco:
        flash(f"Preco do plano: {erro_preco}", "error")
        return redirect(url_for("financeiro") + "#novo-plano")

    duracao, erro_duracao = _parse_duracao_dias(request.form.get("duracao_dias", ""))
    if erro_duracao:
        flash(erro_duracao, "error")
        return redirect(url_for("financeiro") + "#novo-plano")

    nome = (request.form.get("nome") or "").strip()
    if not nome:
        flash("Informe o nome do plano.", "error")
        return redirect(url_for("financeiro") + "#novo-plano")

    payload = {
        "nome": nome,
        "descricao": (request.form.get("descricao") or "").strip(),
        "preco": preco,
        "duracao_dias": duracao,
        "recorrente": True if request.form.get("recorrente") else False,

        "profissional_id": _to_uuid_or_none(_current_personal_id()),
    }
    result = _insert(TABLE_PLANOS, payload)
    for coluna in ("profissional_id", "duracao_dias"):
        if not result["ok"] and _missing_column_error(result["error"], coluna):
            payload.pop(coluna, None)
            result = _insert(TABLE_PLANOS, payload)


    aluno_ids = [
        aluno_id
        for aluno_id in request.form.getlist("aluno_ids")
        if aluno_id and _owned_student_or_none(aluno_id)
    ]
    legacy_aluno_id = request.form.get("aluno_id", "")
    if legacy_aluno_id and legacy_aluno_id not in aluno_ids and _owned_student_or_none(legacy_aluno_id):
        aluno_ids.append(legacy_aluno_id)
    alunos_vinculados = True
    if result["ok"] and aluno_ids:
        plano_criado = result["data"][0] if result.get("data") else {}
        plano_id = plano_criado.get("id")
        if plano_id:
            for aluno_id in aluno_ids:
                vinculo = _update(TABLE_ALUNOS, aluno_id, {"plano": plano_id})
                if not vinculo["ok"] and _missing_column_error(vinculo["error"], "plano"):
                    vinculo = _update(TABLE_ALUNOS, aluno_id, {"plano_id": plano_id})
                alunos_vinculados = alunos_vinculados and vinculo["ok"]
    if result["ok"] and aluno_ids and not alunos_vinculados:
        flash("Plano criado, mas nao foi possivel vincular todos os alunos selecionados.", "error")
    else:
        flash("Plano criado com sucesso." if result["ok"] else _plan_table_error_message(result["error"]), "success" if result["ok"] else "error")
    return redirect(url_for("financeiro"))


@app.route("/financeiro/planos/<plano_id>", methods=["GET", "POST"])
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def gerenciar_plano(plano_id: str):
    if request.method == "GET":
        if not _owned_plan_or_none(plano_id):
            flash("Plano nao encontrado.", "error")
            return redirect(url_for("financeiro"))
        return redirect(url_for("financeiro", editar_plano_id=plano_id) + "#editar-plano")

    csrf_error = _require_csrf()
    if csrf_error:
        flash(csrf_error, "error")
        return redirect(url_for("financeiro", editar_plano_id=plano_id) + "#editar-plano")

    if not _owned_plan_or_none(plano_id):
        flash("Plano nao encontrado.", "error")
        return redirect(url_for("financeiro"))

    preco, erro_preco = _money_to_float_strict(request.form.get("preco", ""))
    if erro_preco:
        flash(f"Preco do plano: {erro_preco}", "error")
        return redirect(url_for("financeiro", editar_plano_id=plano_id) + "#editar-plano")

    duracao, erro_duracao = _parse_duracao_dias(request.form.get("duracao_dias", ""))
    if erro_duracao:
        flash(erro_duracao, "error")
        return redirect(url_for("financeiro", editar_plano_id=plano_id) + "#editar-plano")

    nome = (request.form.get("nome") or "").strip()
    if not nome:
        flash("Informe o nome do plano.", "error")
        return redirect(url_for("financeiro", editar_plano_id=plano_id) + "#editar-plano")

    payload = {
        "nome": nome,
        "descricao": (request.form.get("descricao") or "").strip(),
        "preco": preco,
        "duracao_dias": duracao,
        "recorrente": True if request.form.get("recorrente") else False,
    }
    result = _update(TABLE_PLANOS, plano_id, payload)
    if not result["ok"] and _missing_column_error(result["error"], "duracao_dias"):
        payload.pop("duracao_dias", None)
        result = _update(TABLE_PLANOS, plano_id, payload)
    flash("Plano atualizado com sucesso." if result["ok"] else _plan_table_error_message(result["error"]), "success" if result["ok"] else "error")
    return redirect(url_for("financeiro"))


@app.post("/financeiro/planos/<plano_id>/excluir")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def excluir_plano(plano_id: str):
    csrf_error = _require_csrf()
    if csrf_error:
        flash(csrf_error, "error")
        return redirect(url_for("financeiro"))

    if not _owned_plan_or_none(plano_id):
        flash("Plano nao encontrado.", "error")
        return redirect(url_for("financeiro"))


    alunos_com_plano = [
        aluno
        for aluno in _students()
        if str(_first(aluno, "plano", "plano_id", default="")) == str(plano_id)
    ]
    for aluno in alunos_com_plano:
        aluno_id = str(aluno.get("id", ""))
        if not aluno_id:
            continue
        result_vinculo = _update_raw(TABLE_ALUNOS, aluno_id, {"plano": None, "plano_id": None})
        if not result_vinculo["ok"] and _missing_column_error(result_vinculo["error"], "plano_id"):
            _update_raw(TABLE_ALUNOS, aluno_id, {"plano": None})
        elif not result_vinculo["ok"] and _missing_column_error(result_vinculo["error"], "plano"):
            _update_raw(TABLE_ALUNOS, aluno_id, {"plano_id": None})

    result = _delete(TABLE_PLANOS, plano_id)
    flash("Plano excluido com sucesso." if result["ok"] else (result["error"] or "Nao foi possivel excluir o plano."), "success" if result["ok"] else "error")
    return redirect(url_for("financeiro"))


@app.route("/agenda-aluno")
@app.route("/agenda-aluno.html")
@app.route("/aluno/agenda")
@login_required
@role_required("Aluno")
def agenda_aluno():
    aluno = _current_student_row()


    personal_do_aluno = _current_student_personal_id()
    horarios = []
    agendamentos = []
    for item in _schedule_rows():
        if item["status_classe"] in ("disponivel", "pendente") and not item.get("aluno_id"):
            if _belongs_to_student_personal(item, personal_do_aluno):
                horarios.append(item)
        elif aluno and item.get("aluno_id") == aluno.get("id") and item["status_classe"] != "cancelado":
            item["pode_cancelar"] = item["status_classe"] in {"agendado", "confirmado", "pendente"}
            agendamentos.append(item)
    return render_template(
        "agenda-aluno.html",
        horarios_disponiveis=horarios,
        agendamentos=agendamentos,
        marcar_aula_url=url_for("marcar_aula_aluno"),
        cancelar_agendamento_url_base="/agenda/cancelar-agendamento",
        total_compromissos=len(agendamentos),
        **_student_context("agenda"),
    )


@app.get("/meu-treino")
@login_required
@role_required("Aluno")
def meu_treino_legacy_redirect():
    return redirect(url_for("aluno_meu_treino"))


@app.post("/agenda/marcar")
@login_required
@role_required("Aluno")
def marcar_aula_aluno():
    csrf_error = _require_csrf()
    if csrf_error:
        flash(csrf_error, "error")
        return redirect(url_for("agenda_aluno"))
    aluno = _current_student_row()
    if not aluno:
        flash("Aluno nao localizado para este login.", "error")
        return redirect(url_for("agenda_aluno"))
    horario_id = request.form.get("horario_id")
    if not horario_id:
        flash("Horario invalido.", "error")
        return redirect(url_for("agenda_aluno"))


    horario_result = _select_one(TABLE_AGENDA, horario_id)
    horario = horario_result["data"] if horario_result["ok"] else None
    if not horario:
        flash("Horario nao encontrado.", "error")
        return redirect(url_for("agenda_aluno"))
    if not _belongs_to_student_personal(horario, _current_student_personal_id()):
        flash("Horario nao encontrado.", "error")
        return redirect(url_for("agenda_aluno"))
    if str(_first(horario, "aluno_id", default="")).strip():
        flash("Esse horario ja foi preenchido. Escolha outro.", "error")
        return redirect(url_for("agenda_aluno"))

    result = _update(
        TABLE_AGENDA,
        horario_id,
        {
            "aluno_id": aluno.get("id"),
            "status": "agendado",
        },
    )
    if result["ok"]:
        compromisso = next((item for item in _schedule_rows() if str(item.get("id", "")) == str(horario_id)), {})
        _notify_student_booked_class_safely(aluno, compromisso)
    flash("Aula marcada com sucesso." if result["ok"] else (result["error"] or "Nao foi possivel marcar a aula."), "success" if result["ok"] else "error")
    return redirect(url_for("agenda_aluno"))


@app.post("/agenda/cancelar-agendamento/<agenda_id>")
@login_required
@role_required("Aluno")
def cancelar_agendamento_aluno(agenda_id: str):
    csrf_error = _require_csrf()
    if csrf_error:
        flash(csrf_error, "error")
        return redirect(url_for("agenda_aluno"))

    aluno = _current_student_row()
    agenda_result = _select_one(TABLE_AGENDA, agenda_id)
    agenda_item = agenda_result["data"] if agenda_result["ok"] else None
    if not aluno or not agenda_item or agenda_item.get("aluno_id") != aluno.get("id"):
        flash("Agendamento nao encontrado para este aluno.", "error")
        return redirect(url_for("agenda_aluno"))

    result = _update_raw(TABLE_AGENDA, agenda_id, {"aluno_id": None, "status": "disponivel"})
    flash("Agendamento cancelado." if result["ok"] else (result["error"] or "Nao foi possivel cancelar o agendamento."), "success" if result["ok"] else "error")
    return redirect(url_for("agenda_aluno"))


@app.get("/aluno/dashboard")
@app.get("/aluno_dashboard.html")
@login_required
@role_required("Aluno")
def aluno_dashboard():
    aluno = _current_student_row() or {}
    aluno_id = aluno.get("id")
    todos_treinos = _trainings(aluno_id) if aluno_id else []
    treinos_lista = [item for item in todos_treinos if item.get("status") != "Arquivado"]
    avaliacoes_lista = _assessments(aluno_id) if aluno_id else []
    ultima_conclusao = _treinos_ultima_conclusao(aluno_id)


    hoje = _hoje_local().isoformat()
    treinos_do_dia = []
    treinos_concluidos_hoje = 0
    for treino in _treinos_relevantes_hoje(treinos_lista):
        data_conclusao = ultima_conclusao.get(str(treino.get("id")), "")
        if data_conclusao.startswith(hoje):
            treinos_concluidos_hoje += 1
            continue
        treino_filtrado = _filtrar_exercicios_hoje(treino)
        exercicios_hoje = treino_filtrado.get("exercicios_lista") or []
        exercicio_destaque = exercicios_hoje[0] if exercicios_hoje else {}
        treino_filtrado["exercicio_destaque"] = exercicio_destaque.get("nome", "Exercicio principal")
        treino_filtrado["exercicio_destaque_imagem"] = exercicio_destaque.get("imagem_url", "")
        detalhes_exercicio = " · ".join(
            parte for parte in [
                exercicio_destaque.get("prescricao"),
                f"Carga: {exercicio_destaque['carga']}" if exercicio_destaque.get("carga") else "",
                f"Descanso: {exercicio_destaque['descanso']}" if exercicio_destaque.get("descanso") else "",
            ] if parte
        )
        treino_filtrado["prescricao"] = (
            detalhes_exercicio
            or treino_filtrado.get("observacoes")
            or "Toque em Iniciar treino para ver todos os exercicios."
        )
        treino_filtrado["iniciar_url"] = url_for("aluno_treino_execucao", treino_id=treino_filtrado.get("id", ""))
        treinos_do_dia.append(treino_filtrado)
    total_checkins_agenda = len([item for item in _schedule_rows() if aluno_id and item.get("aluno_id") == aluno_id and item.get("status_slug") == "concluido"])
    total_treinos_concluidos_app = (
        len([
            row
            for row in _load_rows(TABLE_EXECUCOES, filters={"aluno_id": aluno_id, "status": "concluido"})
            if _e_conclusao_de_treino(row)
        ])
        if aluno_id
        else 0
    )
    return render_template(
        "aluno_dashboard.html",
        treinos_do_dia=treinos_do_dia,
        treinos_concluidos_hoje=treinos_concluidos_hoje,
        total_checkins=total_checkins_agenda + total_treinos_concluidos_app,
        total_checkins_aluno=total_treinos_concluidos_app,
        total_checkins_personal=total_checkins_agenda,
        total_avaliacoes=len(avaliacoes_lista),
        iniciar_treino_url=treinos_do_dia[0]["iniciar_url"] if treinos_do_dia else url_for("aluno_meu_treino"),
        **_student_context("dashboard"),
    )


@app.get("/aluno/treinos")
@app.get("/aluno/meu-treino")
@app.get("/aluno_meu_treino.html")
@login_required
@role_required("Aluno")
def aluno_meu_treino():
    aluno = _current_student_row() or {}
    aluno_id = aluno.get("id")
    todos_treinos = _trainings(aluno_id) if aluno_id else []
    treinos_lista = [item for item in todos_treinos if item.get("status") != "Arquivado"]
    ultima_conclusao = _treinos_ultima_conclusao(aluno_id)


    hoje = _hoje_local().isoformat()
    for item in treinos_lista:
        data_conclusao = ultima_conclusao.get(str(item.get("id")), "")
        item["concluido_hoje"] = bool(data_conclusao) and data_conclusao.startswith(hoje)
        item["ultima_conclusao_label"] = _fmt_date(data_conclusao) if data_conclusao else ""
    treino_padrao = _treino_relevante_hoje(treinos_lista) or (treinos_lista[0] if treinos_lista else {})
    treino_id = request.args.get("treino_id", "")
    if treino_id:
        treino_ativo = next((item for item in todos_treinos if item["id"] == treino_id), treino_padrao)
    else:
        treino_ativo = treino_padrao
    treino_index = treinos_lista.index(treino_ativo) if treino_ativo in treinos_lista else 0
    treino_anterior = treinos_lista[treino_index - 1] if treinos_lista and treino_index > 0 else None
    treino_proximo = treinos_lista[treino_index + 1] if treinos_lista and treino_index < len(treinos_lista) - 1 else None
    if treino_ativo:
        concluidos = _exercicios_concluidos(aluno_id, treino_ativo.get("id"))
        treino_ativo = {
            **treino_ativo,
            "exercicios_lista": [
                {**exercicio, "status_concluido": str(exercicio.get("id")) in concluidos}
                for exercicio in treino_ativo.get("exercicios_lista", [])
            ],
        }
    return render_template(
        "aluno_meu_treino.html",
        treinos=treinos_lista,
        total_treinos=len(treinos_lista),
        total_treinos_resumo=len(treinos_lista),
        treino=treino_ativo,
        treino_ativo_id=treino_ativo.get("id", ""),
        treino_total_exercicios=treino_ativo.get("total_exercicios", 0),
        treino_series_resumo=sum(1 for _ in treino_ativo.get("exercicios_lista", [])),
        treino_status_resumo=treino_ativo.get("status", "Nao iniciado"),
        treino_detalhes_destino=url_for("aluno_meu_treino", treino_id=treino_ativo.get("id", "")) if treino_ativo else url_for("aluno_meu_treino"),
        treino_iniciar_destino=url_for("aluno_treino_execucao", treino_id=treino_ativo.get("id", "")) if treino_ativo else url_for("aluno_meu_treino"),
        treino_anterior_url=url_for("aluno_meu_treino", treino_id=treino_anterior["id"]) if treino_anterior else "",
        treino_anterior_destino=url_for("aluno_meu_treino", treino_id=treino_anterior["id"]) if treino_anterior else "",
        treino_proximo_url=url_for("aluno_meu_treino", treino_id=treino_proximo["id"]) if treino_proximo else "",
        treino_proximo_destino=url_for("aluno_meu_treino", treino_id=treino_proximo["id"]) if treino_proximo else "",
        retorno_treinos_destino=url_for("aluno_meu_treino"),
        aluno_treino_detalhe_url_base="/aluno/meu-treino",
        aluno_treino_detalhe_base="/aluno/meu-treino",
        iniciar_treino_url_base="/aluno/treino",
        iniciar_treino_base="/aluno/treino",
        aluno_treino_execucao_url_base="/aluno/treino",
        historico_treinos=_treino_history(aluno_id) if aluno_id else [],
        historico_aberto=request.args.get("concluido") == "1",
        **_student_context("meu_treino"),
    )


MESES_LABELS = [
    "Janeiro", "Fevereiro", "Março", "Abril", "Maio", "Junho",
    "Julho", "Agosto", "Setembro", "Outubro", "Novembro", "Dezembro",
]


@app.get("/aluno/checkins")
@login_required
@role_required("Aluno")
def aluno_checkins():
\
\
\
\

    aluno = _current_student_row() or {}
    aluno_id = aluno.get("id")
    historico = _treino_history(aluno_id) if aluno_id else []
    hoje = _hoje_local()

    grupos: List[Dict[str, Any]] = []
    grupo_atual: Optional[Dict[str, Any]] = None
    total_mes = 0
    total_segundos = 0
    for item in historico:
        dt = item.get("data_dt")
        segundos = item.get("duracao_segundos") or 0
        total_segundos += segundos
        if dt:
            chave = (dt.year, dt.month)
            rotulo_mes = f"{MESES_LABELS[dt.month - 1]} de {dt.year}"
            if dt.date() == hoje:
                dia_relativo = "Hoje"
            elif dt.date() == hoje - timedelta(days=1):
                dia_relativo = "Ontem"
            else:
                dia_relativo = ""
            if chave == (hoje.year, hoje.month):
                total_mes += 1
            dia_semana = DIAS_SEMANA_LABELS[DIAS_SEMANA[dt.weekday()]]
            dia_numero = dt.strftime("%d")
            mes_curto = MESES_LABELS[dt.month - 1][:3].lower()
        else:
            chave = (0, 0)
            rotulo_mes = "Sem data"
            dia_relativo = ""
            dia_semana = ""
            dia_numero = "--"
            mes_curto = ""
        if grupo_atual is None or grupo_atual["chave"] != chave:
            grupo_atual = {"chave": chave, "rotulo": rotulo_mes, "itens": [], "total_segundos": 0}
            grupos.append(grupo_atual)
        grupo_atual["itens"].append(
            {
                **item,
                "dia_semana": dia_semana,
                "dia_numero": dia_numero,
                "mes_curto": mes_curto,
                "dia_relativo": dia_relativo,
            }
        )
        grupo_atual["total_segundos"] += segundos
    for grupo in grupos:
        grupo["total_label"] = _fmt_duracao(grupo["total_segundos"])
        grupo.pop("chave", None)

    return render_template(
        "aluno_checkins.html",
        grupos_checkins=grupos,
        total_checkins=len(historico),
        total_checkins_mes=total_mes,
        tempo_total_label=_fmt_duracao(total_segundos) or "0 min",
        mes_atual_label=MESES_LABELS[hoje.month - 1],
        hoje_iso=hoje.isoformat(),
        checkin_data_minima=(hoje - timedelta(days=CHECKIN_RETROATIVO_MAX_DIAS)).isoformat(),
        **_student_context("checkins"),
    )


@app.post("/aluno/checkin/<execucao_id>/ajustar")
@login_required
@role_required("Aluno")
def aluno_ajustar_checkin(execucao_id: str):
\
\
\

    destino = _destino_seguro(request.form.get("voltar"), url_for("aluno_checkins"))
    csrf_error = _require_csrf()
    if csrf_error:
        flash(csrf_error, "error")
        return redirect(destino)
    aluno = _current_student_row() or {}
    aluno_id = str(aluno.get("id") or "").strip()
    rows = _load_rows(TABLE_EXECUCOES, filters={"id": str(execucao_id or "").strip()}) if aluno_id else []
    row = rows[0] if rows else None
    if not row or str(_first(row, "aluno_id", default="")) != aluno_id or not _e_conclusao_de_treino(row):
        flash("Check-in nao encontrado.", "error")
        return redirect(destino)
    ok, mensagem = _ajustar_checkin(execucao_id, row, request.form)
    flash(mensagem, "success" if ok else "error")
    return redirect(destino)


@app.get("/aluno/treinos/iniciar")
@app.get("/aluno_treino_execucao.html")
@login_required
@role_required("Aluno")
def iniciar_treino_aluno_redirect():
    aluno = _current_student_row() or {}
    aluno_id = aluno.get("id")
    treinos_lista = _trainings(aluno_id) if aluno_id else []
    treino_id = request.args.get("treino_id", "")
    if treino_id and any(item["id"] == treino_id for item in treinos_lista):
        return redirect(url_for("aluno_treino_execucao", treino_id=treino_id))
    if treinos_lista:
        treino_padrao = _treino_relevante_hoje(treinos_lista) or treinos_lista[0]
        return redirect(url_for("aluno_treino_execucao", treino_id=treino_padrao["id"]))
    return redirect(url_for("aluno_meu_treino"))


@_request_memo
def _current_student_aluno_ids() -> set:
\
\
\
\

    current = _session_user()
    email = str(current.get("email") or "").strip().lower()
    auth_id = str(current.get("auth_user_id") or "").strip()
    uid = str(current.get("id") or "").strip()
    ids: set = set()
    for row in _load_rows(TABLE_ALUNOS):
        row_id = str(_first(row, "id", default="")).strip()
        if not row_id:
            continue
        row_email = str(_first(row, "email", default="")).strip().lower()
        row_auth = str(_first(row, "auth_user_id", default="")).strip()
        if (
            (email and row_email == email)
            or (auth_id and row_auth == auth_id)
            or (uid and row_id == uid)
        ):
            ids.add(row_id)
    return ids


def _student_training_or_none(treino_id: str, aluno: Dict[str, Any]) -> Optional[Dict[str, Any]]:
\
\
\
\
\
\

    alvo = str(treino_id or "").strip()
    if not alvo:
        return None
    aluno_id = str((aluno or {}).get("id") or "").strip()
    if aluno_id:
        treino = next(
            (item for item in _trainings(aluno_id) if str(item.get("id") or "").strip() == alvo),
            None,
        )
        if treino:
            return treino
    resultado = _select_one(TABLE_TREINOS, alvo)
    row = resultado.get("data") if resultado.get("ok") else None
    if not row:
        return None
    treino_aluno_id = str(_first(row, "aluno_id", default="")).strip()
    if not treino_aluno_id or treino_aluno_id not in _current_student_aluno_ids():
        return None
    return next(
        (item for item in _trainings(treino_aluno_id) if str(item.get("id") or "").strip() == alvo),
        None,
    )


@app.get("/aluno/treino/<treino_id>/execucao")
@login_required
@role_required("Aluno")
def aluno_treino_execucao(treino_id: str):
    aluno = _current_student_row() or {}
    aluno_id = aluno.get("id")
    treino = _student_training_or_none(treino_id, aluno)
    if not treino:
        flash("Treino nao encontrado.", "error")
        return redirect(url_for("aluno_meu_treino"))
    concluidos = _exercicios_concluidos(aluno_id, treino_id)
    exercicios = []
    for index, exercicio in enumerate(treino.get("exercicios_lista", []), start=1):
        ex_id = exercicio.get("id") or f"ex-{index}"
        is_concluido = str(ex_id) in concluidos
        exercicios.append(
            {
                **exercicio,
                "id": ex_id,
                "status": "Concluido" if is_concluido else exercicio.get("status", "Pendente"),
                "status_classe": "concluido" if is_concluido else "pendente",
            }
        )
    cronometro = _training_timer_state(treino_id)
    treino_iniciado = cronometro["iniciado"]
    treino_rodando = cronometro["rodando"]
    execucao_elapsed = cronometro["elapsed"]
    exercicio_destaque = next((ex for ex in exercicios if ex.get("video_url") or ex.get("imagem_url")), None)
    video_destaque_raw = treino.get("video_url") or (exercicio_destaque.get("video_url") if exercicio_destaque else "")
    video_destaque_embed = _embed_video_url(video_destaque_raw)
    video_destaque_direto = (
        video_destaque_raw
        if not video_destaque_embed and re.search(r"\.(mp4|webm|ogg)(\?|#|$)", video_destaque_raw, re.IGNORECASE)
        else ""
    )
    imagem_destaque = exercicio_destaque.get("imagem_url", "") if exercicio_destaque else ""
    exercicio_destaque_nome = exercicio_destaque.get("nome", "") if exercicio_destaque else ""
    return render_template(
        "aluno_treino_execucao.html",
        treino=treino,
        treino_id=treino_id,
        exercicios=exercicios,
        video_destaque_raw=video_destaque_raw,
        video_destaque_embed=video_destaque_embed,
        video_destaque_direto=video_destaque_direto,
        imagem_destaque=imagem_destaque,
        exercicio_destaque_nome=exercicio_destaque_nome,
        registrar_serie_destino=url_for("registrar_serie_treino", treino_id=treino_id),
        registrar_serie_url=url_for("registrar_serie_treino", treino_id=treino_id),
        desmarcar_serie_destino=url_for("desmarcar_serie_treino", treino_id=treino_id),
        iniciar_treino_url=url_for("iniciar_treino_execucao", treino_id=treino_id),
        concluir_treino_destino=url_for("concluir_treino_execucao", treino_id=treino_id),
        concluir_treino_url=url_for("concluir_treino_execucao", treino_id=treino_id),
        treino_iniciado=treino_iniciado,
        treino_rodando=treino_rodando,
        execucao_elapsed=execucao_elapsed,
        cronometro_url=url_for("cronometro_treino_execucao", treino_id=treino_id),
        atualizar_carga_url=url_for("atualizar_carga_exercicio", treino_id=treino_id),
        atualizar_series_url=url_for("atualizar_series_exercicio", treino_id=treino_id),
        treino_proximo_destino="",
        retorno_treinos_destino=url_for("aluno_meu_treino"),
        **_student_context("meu_treino"),
    )


@app.post("/aluno/treino/<treino_id>/iniciar")
@login_required
@role_required("Aluno")
def iniciar_treino_execucao(treino_id: str):
    csrf_error = _require_csrf()
    if csrf_error:
        flash(csrf_error, "error")
        return redirect(url_for("aluno_treino_execucao", treino_id=treino_id))


    if not _training_timer_state(treino_id)["iniciado"]:
        agora_iso = _agora_local().isoformat()
        inicios = _training_start_map()
        inicios[str(treino_id)] = agora_iso
        session["execucao_inicio"] = inicios
        session.modified = True
        _training_timer_write(treino_id, 0, agora_iso)


        aluno = _current_student_row() or {}
        if aluno.get("id"):
            _abrir_execucao_ao_vivo(aluno.get("id"), treino_id)
    return redirect(url_for("aluno_treino_execucao", treino_id=treino_id))


@app.post("/aluno/treino/<treino_id>/cronometro")
@login_required
@role_required("Aluno")
def cronometro_treino_execucao(treino_id: str):
\
\
\
\

    csrf_error = _require_csrf()
    if csrf_error:
        return {"ok": False, "erro": csrf_error}, 400

    acao = (request.form.get("acao") or "").strip().lower()
    estado = _training_timer_state(treino_id)
    if not estado["iniciado"]:
        return {"ok": False, "erro": "Treino nao iniciado."}, 400

    if acao == "pausar":
        if estado["rodando"]:
            _training_timer_write(treino_id, estado["elapsed"], "")
    elif acao == "retomar":
        if not estado["rodando"]:
            _training_timer_write(treino_id, estado["acumulado"], _agora_local().isoformat())
    else:
        return {"ok": False, "erro": "Acao invalida."}, 400

    estado = _training_timer_state(treino_id)
    return {"ok": True, "rodando": estado["rodando"], "elapsed": estado["elapsed"]}, 200


@app.post("/aluno/treino/<treino_id>/serie")
@login_required
@role_required("Aluno")
def registrar_serie_treino(treino_id: str):
    csrf_error = _require_csrf()
    if csrf_error:
        flash(csrf_error, "error")
        return redirect(url_for("aluno_treino_execucao", treino_id=treino_id))
    aluno = _current_student_row() or {}
    result = _insert(
        TABLE_EXECUCOES,
        {
            "aluno_id": aluno.get("id"),
            "treino_id": treino_id,
            "exercicio_id": request.form.get("exercicio_id"),
            "serie_registrada": True,
            "created_at": _agora_local().isoformat(),
        },
    )
    flash("Serie registrada." if result["ok"] else (result["error"] or "Nao foi possivel registrar a serie."), "success" if result["ok"] else "error")
    return redirect(url_for("aluno_treino_execucao", treino_id=treino_id))


@app.post("/aluno/treino/<treino_id>/serie/desmarcar")
@login_required
@role_required("Aluno")
def desmarcar_serie_treino(treino_id: str):
    csrf_error = _require_csrf()
    if csrf_error:
        flash(csrf_error, "error")
        return redirect(url_for("aluno_treino_execucao", treino_id=treino_id))
    aluno = _current_student_row() or {}
    exercicio_id = request.form.get("exercicio_id", "")
    result = _delete_by(
        TABLE_EXECUCOES,
        {
            "aluno_id": aluno.get("id"),
            "treino_id": treino_id,
            "exercicio_id": exercicio_id,
            "serie_registrada": True,
        },
    )
    flash("Marcacao removida." if result["ok"] else (result["error"] or "Nao foi possivel desmarcar."), "success" if result["ok"] else "error")
    return redirect(url_for("aluno_treino_execucao", treino_id=treino_id))


@app.post("/aluno/treino/<treino_id>/carga")
@login_required
@role_required("Aluno")
def atualizar_carga_exercicio(treino_id: str):
\
\
\
\
\

    csrf_error = _require_csrf()
    if csrf_error:
        return {"ok": False, "erro": csrf_error}, 400
    aluno = _current_student_row() or {}
    treino = _student_training_or_none(treino_id, aluno)
    if not treino:
        return {"ok": False, "erro": "Treino nao encontrado."}, 404

    exercicio_id = (request.form.get("exercicio_id") or "").strip()
    alterado = _definir_carga_exercicio(
        treino.get("exercicios_raw"), exercicio_id, request.form.get("carga")
    )
    if not alterado:
        return {"ok": False, "erro": "Nao foi possivel alterar a carga deste exercicio."}, 400

    result = _gravar_linhas_exercicios(treino, alterado["linhas"])
    if not result["ok"]:
        return {"ok": False, "erro": result["error"] or "Nao foi possivel salvar a carga."}, 400
    return {"ok": True, "carga": alterado["carga"]}, 200


@app.post("/aluno/treino/<treino_id>/series")
@login_required
@role_required("Aluno")
def atualizar_series_exercicio(treino_id: str):
\
\
\
\

    csrf_error = _require_csrf()
    if csrf_error:
        return {"ok": False, "erro": csrf_error}, 400
    aluno = _current_student_row() or {}
    treino = _student_training_or_none(treino_id, aluno)
    if not treino:
        return {"ok": False, "erro": "Treino nao encontrado."}, 404

    alterado = _definir_series_reps_exercicio(
        treino.get("exercicios_raw"),
        (request.form.get("exercicio_id") or "").strip(),
        request.form.get("series"),
        request.form.get("repeticoes"),
    )
    if not alterado:
        return {"ok": False, "erro": "Use de 1 a 20 series e de 1 a 100 repeticoes."}, 400

    result = _gravar_linhas_exercicios(treino, alterado["linhas"])
    if not result["ok"]:
        return {"ok": False, "erro": result["error"] or "Nao foi possivel salvar as series."}, 400
    return {"ok": True, "series": alterado["series"], "repeticoes": alterado["repeticoes"]}, 200


def _gravar_linhas_exercicios(treino: Dict[str, Any], linhas: List[str]) -> Dict[str, Any]:

    treino_row_id = str(treino.get("id") or "").strip()


    payload: Dict[str, Any] = {
        "exercicios_raw": "\n".join(linhas),
        "exercicios": linhas,
    }
    result = _update(TABLE_TREINOS, treino_row_id, payload)


    for _ in range(len(payload)):
        if result["ok"] or len(payload) <= 1:
            break


        faltante = next(
            (
                coluna
                for coluna in sorted(payload, key=len, reverse=True)
                if _missing_column_error(result["error"], coluna)
            ),
            "",
        )
        if not faltante:
            break
        payload.pop(faltante, None)
        result = _update(TABLE_TREINOS, treino_row_id, payload)
    return result


@app.post("/aluno/treino/<treino_id>/concluir")
@login_required
@role_required("Aluno")
def concluir_treino_execucao(treino_id: str):
    csrf_error = _require_csrf()
    if csrf_error:
        flash(csrf_error, "error")
        return redirect(url_for("aluno_treino_execucao", treino_id=treino_id))
    aluno = _current_student_row() or {}
    agora = _agora_local()


    cronometro = _training_timer_state(treino_id)
    inicios = _training_start_map()
    inicio_iso = inicios.pop(str(treino_id), "")
    session["execucao_inicio"] = inicios
    session.modified = True
    _training_timer_clear(treino_id)
    iniciado_em = _parse_local_iso(inicio_iso)
    duracao_segundos = cronometro["elapsed"] if cronometro["iniciado"] else None
    payload_conclusao = {
        "aluno_id": aluno.get("id"),
        "treino_id": treino_id,
        "status": "concluido",
        "serie_registrada": False,
        "iniciado_em": (iniciado_em or agora).isoformat(),
        "concluido_em": agora.isoformat(),
        "duracao_segundos": duracao_segundos if duracao_segundos is not None else 0,
        "created_at": agora.isoformat(),
    }


    ao_vivo = _find_live_execucao(aluno.get("id"), treino_id)
    if ao_vivo:
        result = _update_execucao_defensivo(
            ao_vivo.get("id"),
            {
                "status": "concluido",
                "concluido_em": agora.isoformat(),
                "duracao_segundos": duracao_segundos if duracao_segundos is not None else _elapsed_execucao_ao_vivo(ao_vivo),
            },
        )
    elif iniciado_em and _execucao_concluida_recentemente(aluno.get("id"), treino_id, desde=iniciado_em):


        flash("Este treino ja foi finalizado pelo seu personal. Bom trabalho!", "success")
        return redirect(url_for("aluno_meu_treino", concluido="1"))
    else:
        result = _insert_execucao_defensivo(payload_conclusao)
    if result["ok"]:
        if duracao_segundos:
            flash(f"Treino concluido em {_fmt_duracao(duracao_segundos)}! Registrado no seu historico.", "success")
        else:
            flash("Treino concluido! Registrado no seu historico.", "success")
        return redirect(url_for("aluno_meu_treino", concluido="1"))
    flash(result["error"] or "Nao foi possivel concluir o treino.", "error")
    return redirect(url_for("aluno_meu_treino", treino_id=treino_id))


@app.route("/aluno/financeiro", methods=["GET"])
@app.route("/aluno_financeiro.html", methods=["GET"])
@login_required
@role_required("Aluno")
def aluno_financeiro():
    aluno = _current_student_row() or {}
    return render_template(
        "aluno_financeiro.html",
        **_student_financial_context(aluno),
        **_student_context("financeiro"),
    )


@app.get("/aluno/financeiro/mensalidades-pagas.pdf")
@login_required
@role_required("Aluno")
def exportar_financeiro_aluno_pdf():
    aluno = _current_student_row() or {}
    contexto = _student_financial_context(aluno)
    try:
        pdf_buffer = _student_financial_pdf_document(aluno, contexto)
    except ModuleNotFoundError:
        flash("A biblioteca de PDF ainda nao esta instalada no servidor.", "error")
        return redirect(url_for("aluno_financeiro"))
    filename = f"mensalidades-pagas-{_safe_pdf_filename(_first(aluno, 'nome', default='aluno'), fallback='aluno')}.pdf"
    return send_file(pdf_buffer, mimetype="application/pdf", as_attachment=True, download_name=filename)


@app.route("/aluno/mensagens", methods=["GET"])
@app.route("/aluno_mensagens.html", methods=["GET"])
@login_required
@role_required("Aluno")
def aluno_mensagens():
    contact_id = request.args.get("contato_id", "")
    try:
        context = _messages_for_student(contact_id)
    except Exception:
        app.logger.exception("Erro ao carregar mensagens do aluno")
        flash("Nao foi possivel carregar suas mensagens agora. Tente novamente em instantes.", "error")
        context = {
            "contatos": [],
            "conversa_ativa": {},
            "mensagens": [],
            "ultima_mensagem_id": "",
        }
    return render_template(
        "aluno_mensagens.html",
        enviar_mensagem_url=url_for("enviar_mensagem_aluno"),
        canal_mensagem="painel_aluno",
        **context,
        **_student_context("mensagens"),
    )


@app.post("/aluno/mensagens/enviar")
@login_required
@role_required("Aluno")
def enviar_mensagem_aluno():
    csrf_error = _require_csrf()
    if csrf_error:
        flash(csrf_error, "error")
        return redirect(url_for("aluno_mensagens"))


    aluno_id = _to_uuid_or_none(str(_first(_current_student_row() or {}, "id", default="")).strip())
    if not aluno_id:
        flash("Aluno nao localizado para este login.", "error")
        return redirect(url_for("aluno_mensagens"))
    profissional_id = _to_uuid_or_none(request.form.get("contato_id"))
    if not profissional_id or str(profissional_id) not in _student_contact_personal_ids():
        flash("Voce so pode enviar mensagem para o seu personal.", "error")
        return redirect(url_for("aluno_mensagens"))
    payload = {
        "contato_id": aluno_id,
        "profissional_id": profissional_id,
        "aluno_id": aluno_id,
        "texto": request.form.get("mensagem"),
        "autor": "Aluno",
        "autor_nome": _student_context("mensagens")["aluno_nome"],
        "canal": request.form.get("canal"),
        "created_at": _agora_local().isoformat(),
    }
    result = _insert(TABLE_MENSAGENS, payload)
    if result["ok"]:
        _notify_new_message_safely(_user_by_id(profissional_id), payload["autor_nome"], "aluno")
    flash("Mensagem enviada." if result["ok"] else _message_table_error_message(result["error"]), "success" if result["ok"] else "error")
    return redirect(url_for("aluno_mensagens", contato_id=request.form.get("contato_id", "")))


@app.route("/aluno/mensagens/contatos", methods=["GET", "POST"])
@app.route("/aluno/mensagens/conversa", methods=["GET", "POST"])
@app.route("/aluno/mensagens/atualizar", methods=["GET", "POST"])
@login_required
@role_required("Aluno")
def aluno_mensagens_redirects():
    return redirect(url_for("aluno_mensagens", contato_id=request.values.get("contato_id", "")))


@app.route("/aluno/mensagens/upload", methods=["GET", "POST"])
@login_required
@role_required("Aluno")
def aluno_mensagens_upload_redirect():
    flash("Upload de arquivo em mensagens ainda nao esta ativo.", "info")
    return redirect(url_for("aluno_mensagens", contato_id=request.values.get("contato_id", "")))


@app.get("/evolucao-aluno")
@app.get("/evolucao-aluno.html")
@app.get("/aluno/evolucao")
@login_required
@role_required("Aluno")
def evolucao_aluno():
    aluno = _current_student_row() or {}
    aluno_id = str(aluno.get("id") or "").strip()
    historico = _assessments(aluno_id) if aluno_id else []
    ultima = historico[0] if historico else {}
    avaliacao_id = str(request.args.get("avaliacao_id") or "").strip()
    selecionada = next((item for item in historico if str(item.get("id")) == avaliacao_id), ultima)
    selecionada_index = historico.index(selecionada) if selecionada in historico else 0
    anterior = historico[selecionada_index + 1] if len(historico) > selecionada_index + 1 else {}
    variacao = {
        "peso": "Sem dados",
        "gordura": "Sem dados",
        "massa_magra": "Sem dados",
        "imc": "Sem dados",
    }
    if anterior:
        for campo in ("peso", "gordura", "massa_magra", "imc"):
            atual = _first(selecionada, campo, default="")
            previo = _first(anterior, campo, default="")
            if atual and previo:
                variacao[campo] = f"{previo} -> {atual}"
    return render_template(
        "evolucao-aluno.html",
        historico_avaliacoes=historico,
        historico=historico,
        ultima_avaliacao=ultima,
        avaliacao_selecionada=selecionada,
        avaliacao_id_selecionada=selecionada.get("id", ""),
        resumo_atual=selecionada,
        peso_atual=selecionada.get("peso", "—"),
        gordura_atual=selecionada.get("gordura", "—"),
        altura_atual=selecionada.get("altura", "—"),
        total_avaliacoes=len(historico),
        resumo_avaliacao=selecionada,
        variacao=variacao,
        aluno_sincronizado=bool(aluno_id),
        aviso_sincronizacao="" if aluno_id else "Seu login ainda não está vinculado a um aluno cadastrado. Use o mesmo email do cadastro do aluno para sincronizar a evolução.",
        **_student_context("evolucao"),
    )


MESES_RELATORIO = [
    "Janeiro", "Fevereiro", "Março", "Abril", "Maio", "Junho",
    "Julho", "Agosto", "Setembro", "Outubro", "Novembro", "Dezembro",
]


def _ano_do_periodo(periodo: Any) -> Optional[int]:
\
\
\
\
\
\

    anos = [int(a) for a in re.findall(r"\b(20\d{2})\b", str(periodo or ""))]
    if not anos:
        return None

    return max(anos)


def _media_mensal_treinos(treinos_por_mes: Dict[str, Any]) -> str:
\
\
\
\
\
\
\

    def _quantidade(mes: str) -> int:
        try:
            return max(0, int(treinos_por_mes.get(mes, 0) or 0))
        except (TypeError, ValueError):
            return 0

    com_treino = [i for i, mes in enumerate(MESES_RELATORIO) if _quantidade(mes) > 0]
    if not com_treino:
        return "—"
    meses = com_treino[-1] - com_treino[0] + 1
    total = sum(_quantidade(mes) for mes in MESES_RELATORIO)
    return f"{total / meses:.1f}".replace(".", ",")


def _gerar_pdf_relatorio(dados: Dict[str, Any]) -> bytes:
\
\
\

    from io import BytesIO
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.units import cm
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib import colors
    from reportlab.platypus import (
        SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, HRFlowable
    )
    from reportlab.lib.enums import TA_LEFT, TA_CENTER

    buf = BytesIO()
    doc = SimpleDocTemplate(
        buf, pagesize=A4,
        leftMargin=2.5*cm, rightMargin=2.5*cm,
        topMargin=2.5*cm, bottomMargin=2.5*cm,
    )

    LARANJA = colors.HexColor("#FF6B00")
    BRANCO  = colors.HexColor("#FFFFFF")
    CINZA   = colors.HexColor("#CCCCCC")
    FUNDO   = colors.HexColor("#1A1A2E")

    def estilo(nome, **kw):
        base = {"fontName": "Helvetica", "fontSize": 10, "leading": 15,
                "textColor": colors.HexColor("#222222"), "alignment": TA_LEFT}
        base.update(kw)
        return ParagraphStyle(nome, **base)

    def texto(valor: Any, padrao: str = "—") -> str:
\
\
\
\
\
\

        bruto = "" if valor is None else str(valor)
        bruto = bruto.strip()
        if not bruto:
            return padrao
        escapado = (
            bruto.replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
        )
        return escapado.replace("\r\n", "\n").replace("\n", "<br/>")

    titulo_st  = estilo("titulo",  fontSize=16, fontName="Helvetica-Bold",
                        textColor=LARANJA, alignment=TA_CENTER, spaceAfter=4)
    secao_st   = estilo("secao",   fontSize=11, fontName="Helvetica-Bold",
                        textColor=LARANJA, spaceBefore=14, spaceAfter=4)
    campo_st   = estilo("campo",   fontSize=10, textColor=colors.HexColor("#333333"), leading=16)
    label_st   = estilo("label",   fontSize=9,  fontName="Helvetica-Bold",
                        textColor=colors.HexColor("#555555"))
    normal_st  = estilo("normal",  fontSize=10, textColor=colors.HexColor("#222222"), leading=16)

    def campo(label: str, valor: str) -> list:
        return [
            Paragraph(label, label_st),
            Paragraph(valor or "—", campo_st),
            Spacer(1, 4),
        ]

    def linha_hr():
        return HRFlowable(width="100%", thickness=0.5,
                          color=colors.HexColor("#DDDDDD"), spaceAfter=6)

    story = []


    story.append(Paragraph("Relatório de Acompanhamento – Personal Trainer", titulo_st))
    story.append(linha_hr())
    story.append(Spacer(1, 4))


    info_data = [
        ["Aluno(a):", Paragraph(texto(dados.get("aluno_nome")), campo_st),
         "Período:", Paragraph(texto(dados.get("periodo")), campo_st)],
        ["Objetivo Inicial:", Paragraph(texto(dados.get("objetivo_inicial")), campo_st),
         "Status:", Paragraph(texto(dados.get("status_objetivos")), campo_st)],
    ]
    info_table = Table(info_data, colWidths=[3.5*cm, 6.5*cm, 2.8*cm, 4.2*cm])
    info_table.setStyle(TableStyle([
        ("FONTNAME",  (0,0), (-1,-1), "Helvetica"),
        ("FONTNAME",  (0,0), (0,-1), "Helvetica-Bold"),
        ("FONTNAME",  (2,0), (2,-1), "Helvetica-Bold"),
        ("FONTSIZE",  (0,0), (-1,-1), 9.5),
        ("TEXTCOLOR", (0,0), (0,-1), colors.HexColor("#555555")),
        ("TEXTCOLOR", (2,0), (2,-1), colors.HexColor("#555555")),
        ("VALIGN",    (0,0), (-1,-1), "TOP"),
        ("BOTTOMPADDING", (0,0), (-1,-1), 5),
    ]))
    story.append(info_table)
    story.append(Spacer(1, 8))


    story.append(Paragraph("1. Sumário Executivo", secao_st))
    story.append(linha_hr())
    story.append(Paragraph(texto(dados.get("sumario")), normal_st))
    story.append(Spacer(1, 8))


    story.append(Paragraph("2. Evolução dos Indicadores Corporais (Exames)", secao_st))
    story.append(linha_hr())
    *campo_exames, _ = campo("Exames analisados (período):", texto(dados.get("exames_periodo")))
    story += campo_exames
    ind_data = [
        ["Gordura corporal:", Paragraph(texto(dados.get("gordura")), campo_st)],
        ["Massa magra:",      Paragraph(texto(dados.get("massa_magra")), campo_st)],
        ["Metabolismo:",      Paragraph(texto(dados.get("metabolismo")), campo_st)],
        ["Saúde geral:",      Paragraph(texto(dados.get("saude_geral")), campo_st)],
    ]
    ind_table = Table(ind_data, colWidths=[5*cm, 12*cm])
    ind_table.setStyle(TableStyle([
        ("FONTNAME",  (0,0), (0,-1), "Helvetica-Bold"),
        ("FONTSIZE",  (0,0), (-1,-1), 9.5),
        ("TEXTCOLOR", (0,0), (0,-1), colors.HexColor("#555555")),
        ("BOTTOMPADDING", (0,0), (-1,-1), 4),
        ("LEFTPADDING", (0,0), (0,-1), 12),
    ]))
    story.append(ind_table)
    story.append(Spacer(1, 8))


    ano_treinos = dados.get("treinos_ano") or ""
    story.append(Paragraph(
        f"3. Assiduidade e Performance nos Treinos{f' — {ano_treinos}' if ano_treinos else ''}",
        secao_st,
    ))
    story.append(linha_hr())

    MESES = ["Janeiro","Fevereiro","Março","Abril","Maio","Junho",
             "Julho","Agosto","Setembro","Outubro","Novembro","Dezembro"]
    treinos_mes = dados.get("treinos_por_mes", {})
    total_treinos = sum(int(v or 0) for v in treinos_mes.values())


    left_meses  = MESES[:6]
    right_meses = MESES[6:]
    header = [
        Paragraph("Mês", label_st),
        Paragraph("Treinos", label_st),
        Paragraph("Mês", label_st),
        Paragraph("Treinos", label_st),
    ]
    mes_rows = [header]
    for lm, rm in zip(left_meses, right_meses):
        mes_rows.append([
            lm, str(treinos_mes.get(lm, 0) or 0),
            rm, str(treinos_mes.get(rm, 0) or 0),
        ])


    mes_rows.append([
        Paragraph("TOTAL DE TREINOS", label_st), str(total_treinos), "", "",
    ])
    mes_table = Table(mes_rows, colWidths=[4.5*cm, 3*cm, 4.5*cm, 3*cm])
    mes_table.setStyle(TableStyle([
        ("FONTNAME",  (0,0), (-1,0), "Helvetica-Bold"),
        ("FONTSIZE",  (0,0), (-1,-1), 9.5),
        ("BACKGROUND",(0,0), (-1,0), colors.HexColor("#F5F5F5")),
        ("BACKGROUND",(0,-1),(-1,-1), colors.HexColor("#FFF3EC")),
        ("FONTNAME",  (0,-1),(0,-1), "Helvetica-Bold"),
        ("GRID",      (0,0), (-1,-2), 0.3, colors.HexColor("#DDDDDD")),
        ("BOX",       (0,0), (-1,-1), 0.5, colors.HexColor("#CCCCCC")),
        ("ALIGN",     (1,0), (1,-1), "CENTER"),
        ("ALIGN",     (3,0), (3,-1), "CENTER"),
        ("BOTTOMPADDING", (0,0), (-1,-1), 5),
        ("TOPPADDING",    (0,0), (-1,-1), 4),
        ("SPAN",      (2,-1), (3,-1)),
    ]))
    story.append(mes_table)
    story.append(Spacer(1, 8))

    perf_data = [
        ["Média mensal (treinos/mês):", _media_mensal_treinos(treinos_mes)],
        ["Pontos fortes:", Paragraph(texto(dados.get("pontos_fortes")), campo_st)],
        ["Meses de maior desempenho:", Paragraph(texto(dados.get("meses_destaque")), campo_st)],
        ["Atenção / Restrições:", Paragraph(texto(dados.get("atencao")), campo_st)],
    ]
    perf_table = Table(perf_data, colWidths=[5.5*cm, 11.5*cm])
    perf_table.setStyle(TableStyle([
        ("FONTNAME",  (0,0), (0,-1), "Helvetica-Bold"),
        ("FONTSIZE",  (0,0), (-1,-1), 9.5),
        ("TEXTCOLOR", (0,0), (0,-1), colors.HexColor("#555555")),
        ("BOTTOMPADDING", (0,0), (-1,-1), 5),
        ("VALIGN",    (0,0), (-1,-1), "TOP"),
    ]))
    story.append(perf_table)
    story.append(Spacer(1, 8))


    story.append(Paragraph("4. Comentários Técnicos", secao_st))
    story.append(linha_hr())
    story.append(Paragraph(texto(dados.get("comentarios")), normal_st))
    story.append(Spacer(1, 8))


    story.append(Paragraph("5. Conclusão e Próximos Passos", secao_st))
    story.append(linha_hr())
    story.append(Paragraph(texto(dados.get("conclusao")), normal_st))
    story.append(Spacer(1, 8))

    recs = [r for r in [dados.get(f"rec{i}","") for i in range(1,5)] if r]
    if recs:
        story.append(Paragraph("Recomendações para o próximo período:", label_st))
        story.append(Spacer(1, 3))
        for rec in recs:
            story.append(Paragraph("• " + texto(rec, ""), normal_st))

    story.append(Spacer(1, 24))
    story.append(linha_hr())
    from datetime import date as _date
    story.append(Paragraph(
        f"Relatório gerado em {_date.today().strftime('%d/%m/%Y')} — CONFIE Personal",
        estilo("rodape", fontSize=8, textColor=colors.HexColor("#AAAAAA"), alignment=TA_CENTER)
    ))

    doc.build(story)
    return buf.getvalue()


def _coletar_dados_auto(aluno: Dict[str, Any], periodo: str) -> Dict[str, Any]:

    aluno_id = _first(aluno, "id", default="")
    nome = _first(aluno, "nome", default="Aluno")


    anamnese_r = _select_first_by(TABLE_ANAMNESES, "aluno_id", aluno_id)
    anamnese = anamnese_r.get("data") or {}


    avals_r = _select(TABLE_AVALIACOES, filters={"aluno_id": aluno_id}, order="data", desc=True, limit=2)
    avals = avals_r.get("data") or []


    obs_r = _select(TABLE_OBSERVACOES, filters={"aluno_id": aluno_id}, order="criado_em", desc=True, limit=10)
    obs_list = obs_r.get("data") or []
    comentarios_tecn = "; ".join(
        str(_first(o, "observacao", "texto", "conteudo", default="")).strip()
        for o in obs_list if _first(o, "observacao", "texto", "conteudo", default="")
    )[:800]


    MESES = ["Janeiro","Fevereiro","Março","Abril","Maio","Junho",
             "Julho","Agosto","Setembro","Outubro","Novembro","Dezembro"]
    treinos_por_mes: Dict[str, int] = {m: 0 for m in MESES}


    ano_referencia = _ano_do_periodo(periodo) or _hoje_local().year
    for item in _treino_history(aluno_id):


        marcado = item.get("data_dt")
        if not marcado:
            continue


        if marcado.year != ano_referencia:
            continue
        treinos_por_mes[MESES[marcado.month - 1]] += 1


    def _val(row, *keys):
        v = _first(row, *keys, default="")
        return str(v).strip() if v else ""

    def _fmt_aval(aval: Dict[str, Any]) -> str:
        peso  = _val(aval, "peso", "peso_kg")
        gord  = _val(aval, "gordura_corporal", "gordura", "perc_gordura")
        massa = _val(aval, "massa_magra", "massa_muscular")
        parts = []
        if peso:  parts.append(f"Peso: {peso} kg")
        if gord:  parts.append(f"Gordura: {gord}%")
        if massa: parts.append(f"Massa magra: {massa} kg")
        return "; ".join(parts) if parts else "Ver avaliação"

    aval_recente = avals[0] if avals else {}
    aval_antiga  = avals[1] if len(avals) > 1 else {}

    gordura_txt = (
        f"{_val(aval_antiga, 'gordura_corporal','gordura','perc_gordura')} → "
        f"{_val(aval_recente, 'gordura_corporal','gordura','perc_gordura')}"
        if aval_antiga else _val(aval_recente, "gordura_corporal","gordura","perc_gordura")
    ) or "Não informado"

    massa_txt = (
        f"{_val(aval_antiga, 'massa_magra','massa_muscular')} → "
        f"{_val(aval_recente, 'massa_magra','massa_muscular')}"
        if aval_antiga else _val(aval_recente, "massa_magra","massa_muscular")
    ) or "Não informado"

    data_aval_recente = _fmt_date(_val(aval_recente, "data"))

    return {
        "aluno_nome": nome,
        "periodo": periodo or "—",
        "objetivo_inicial": _first(anamnese, "objetivos", default=_first(aluno, "objetivo", default="")),
        "status_objetivos": "Em acompanhamento",
        "sumario": (
            f"Aluno(a) {nome}. "
            + (f"Histórico: {_first(anamnese, 'historico_medico', default='')}. " if _first(anamnese, "historico_medico", default="") else "")
            + (f"Restrições: {_first(anamnese, 'restricoes_fisicas', default='')}. " if _first(anamnese, "restricoes_fisicas", default="") else "")
            + (f"Objetivos: {_first(anamnese, 'objetivos', default='')}." if _first(anamnese, "objetivos", default="") else "")
        ).strip() or "—",
        "exames_periodo": data_aval_recente or "—",
        "gordura": gordura_txt,
        "massa_magra": massa_txt,
        "metabolismo": _val(aval_recente, "metabolismo") or "Não avaliado",
        "saude_geral": _val(aval_recente, "saude_geral", "observacao") or "Ver avaliação",
        "treinos_por_mes": treinos_por_mes,
        "treinos_ano": ano_referencia,
        "pontos_fortes": _first(anamnese, "observacoes", default="") or "—",
        "meses_destaque": "—",
        "atencao": _first(anamnese, "restricoes_fisicas", "lesoes", default="") or "Nenhuma",
        "comentarios": comentarios_tecn or "—",
        "conclusao": f"O(a) aluno(a) {nome} apresentou evolução durante o período. Acompanhamento contínuo recomendado.",
        "rec1": "",
        "rec2": "",
        "rec3": "",
        "rec4": "",
    }


def _enviar_pdf_para_drive(aluno: Dict[str, Any], pdf_bytes: bytes, nome_arquivo: str) -> bool:

    try:
        drive = _drive_service_from_current_user()
        if not drive["service"]:
            return False
        folder_id = _drive_student_folder_id(drive["service"], aluno)
        payload = BytesIO(pdf_bytes)
        media = MediaIoBaseUpload(payload, mimetype="application/pdf", resumable=False)
        uploaded = drive["service"].files().create(
            body={"name": nome_arquivo, "parents": [folder_id]},
            media_body=media,
            fields="id, name, mimeType, createdTime, modifiedTime, webViewLink, webContentLink",
        ).execute()
        _upsert_cached_drive_file(folder_id, uploaded)
        return True
    except Exception as exc:
        app.logger.warning("Não foi possível enviar relatório ao Drive: %s", exc)
        return False


@app.route("/relatorio", methods=["GET"])
@app.route("/relatorio.html", methods=["GET"])
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def relatorio():
    return render_template(
        "relatorio.html",
        alunos=_students(),
        **_personal_context("relatorio"),
    )


@app.post("/relatorio/auto")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def relatorio_auto():
    csrf_error = _require_csrf()
    if csrf_error:
        flash(csrf_error, "error")
        return redirect(url_for("relatorio"))

    aluno_id = request.form.get("aluno_id", "").strip()
    periodo  = request.form.get("periodo", "").strip()

    aluno = next((a for a in _students() if str(a.get("id","")) == aluno_id), None)
    if not aluno:
        flash("Aluno não encontrado.", "error")
        return redirect(url_for("relatorio"))

    try:
        dados = _coletar_dados_auto(aluno, periodo)
        pdf_bytes = _gerar_pdf_relatorio(dados)
        nome_arquivo = f"Relatorio_{str(aluno.get('nome','')).replace(' ','_')}.pdf"
        _enviar_pdf_para_drive(aluno, pdf_bytes, nome_arquivo)
        return send_file(
            BytesIO(pdf_bytes),
            mimetype="application/pdf",
            as_attachment=True,
            download_name=nome_arquivo,
        )
    except Exception as exc:
        app.logger.exception("Erro ao gerar relatório automático")
        flash(f"Não foi possível gerar o relatório: {exc}", "error")
        return redirect(url_for("relatorio"))


@app.post("/relatorio/manual")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def relatorio_manual():
    csrf_error = _require_csrf()
    if csrf_error:
        flash(csrf_error, "error")
        return redirect(url_for("relatorio"))

    f = request.form
    aluno_id = f.get("aluno_id","").strip()
    aluno = next((a for a in _students() if str(a.get("id","")) == aluno_id), None)
    aluno_nome = aluno.get("nome","Aluno") if aluno else f.get("aluno_nome","Aluno")

    MESES = ["Janeiro","Fevereiro","Março","Abril","Maio","Junho",
             "Julho","Agosto","Setembro","Outubro","Novembro","Dezembro"]

    def _treinos_do_mes(indice: int) -> int:
\
\
\
\

        try:
            return max(0, min(999, int(float(str(f.get(f"mes_{indice}", "") or "0").replace(",", ".")))))
        except (TypeError, ValueError, OverflowError):
            return 0

    treinos_por_mes = {MESES[i-1]: _treinos_do_mes(i) for i in range(1, 13)}

    dados = {
        "aluno_nome":       aluno_nome,
        "periodo":          f.get("periodo",""),
        "objetivo_inicial": f.get("objetivo_inicial",""),
        "status_objetivos": f.get("status_objetivos",""),
        "sumario":          f.get("sumario",""),
        "exames_periodo":   f.get("exames_periodo",""),
        "gordura":          f.get("gordura",""),
        "massa_magra":      f.get("massa_magra",""),
        "metabolismo":      f.get("metabolismo",""),
        "saude_geral":      f.get("saude_geral",""),
        "treinos_por_mes":  treinos_por_mes,
        "pontos_fortes":    f.get("pontos_fortes",""),
        "meses_destaque":   f.get("meses_destaque",""),
        "atencao":          f.get("atencao",""),
        "comentarios":      f.get("comentarios",""),
        "conclusao":        f.get("conclusao",""),
        "rec1": f.get("rec1",""), "rec2": f.get("rec2",""),
        "rec3": f.get("rec3",""), "rec4": f.get("rec4",""),
    }

    try:
        pdf_bytes = _gerar_pdf_relatorio(dados)
        nome_arquivo = f"Relatorio_{aluno_nome.replace(' ','_')}.pdf"
        if aluno:
            _enviar_pdf_para_drive(aluno, pdf_bytes, nome_arquivo)
        return send_file(
            BytesIO(pdf_bytes),
            mimetype="application/pdf",
            as_attachment=True,
            download_name=nome_arquivo,
        )
    except Exception as exc:
        app.logger.exception("Erro ao gerar relatório manual")
        flash(f"Não foi possível gerar o relatório: {exc}", "error")
        return redirect(url_for("relatorio"))


@app.route("/configuracoes", methods=["GET", "POST"])
@app.route("/configuracoes.html", methods=["GET", "POST"])
@login_required
def configuracoes():
    role = str(session.get("user_role", "")).strip().lower()
    if role == "aluno":
        return redirect(url_for("aluno_dashboard"))
    usuario = _current_user_row() or {}
    google_calendar = _google_calendar_context()


    config = _load_landing_config()
    if request.method == "POST":
        csrf_error = _require_csrf()
        if csrf_error:
            flash(csrf_error, "error")
        elif request.form.get("acao") == "restaurar":
            ok = _save_landing_config(dict(LANDING_CONFIG_DEFAULTS))
            flash(
                "Textos da pagina inicial restaurados para o padrao." if ok else "Nao foi possivel restaurar os textos.",
                "success" if ok else "error",
            )
            return redirect(url_for("configuracoes"))
        else:


            config = _landing_config_from_form(request.form)
            if _save_landing_config(config):
                flash("Pagina inicial atualizada. Os novos textos ja aparecem no site.", "success")
                return redirect(url_for("configuracoes"))
            flash("Nao foi possivel salvar os textos da pagina inicial.", "error")
    return render_template(
        "configuracoes.html",
        page_title="CONFIE - Configuracoes",
        usuario_email=_first(usuario, "email", default=_session_user().get("email", "")),
        usuario_tipo_conta=_first(usuario, "tipo_conta", default="Personal Trainer"),
        usuario_nascimento=_fmt_date(_first(usuario, "nascimento", default="")) or "Nao informado",
        google_calendar=google_calendar,
        google_calendar_preview=google_calendar.get("events", [])[:3],
        candidatos_pendentes=_pending_personal_candidates() if _current_user_can_approve_personal() else [],
        pode_aprovar_cadastros=_current_user_can_approve_personal(),
        config=config,
        lembrete_msg_aula=_load_lembrete_templates()["aula"],
        lembrete_msg_mensalidade=_load_lembrete_templates()["mensalidade"],
        lembrete_msg_login=_load_lembrete_templates()["login"],
        lembrete_msg_aula_padrao=LEMBRETE_MSG_AULA_DEFAULT,
        lembrete_msg_mensalidade_padrao=LEMBRETE_MSG_MENSALIDADE_DEFAULT,
        lembrete_msg_login_padrao=LEMBRETE_MSG_LOGIN_DEFAULT,
        **_personal_context("configuracoes"),
    )


@app.post("/configuracoes/lembretes")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def salvar_lembrete_templates():

    csrf_error = _require_csrf()
    if csrf_error:
        flash(csrf_error, "error")
        return redirect(url_for("configuracoes") + "#lembretes")
    if (request.form.get("acao") or "").strip() == "restaurar":
        ok = _save_lembrete_templates(
            LEMBRETE_MSG_AULA_DEFAULT, LEMBRETE_MSG_MENSALIDADE_DEFAULT, LEMBRETE_MSG_LOGIN_DEFAULT
        )
        flash("Textos dos lembretes restaurados para o padrao." if ok else "Nao foi possivel restaurar os textos.", "success" if ok else "error")
        return redirect(url_for("configuracoes") + "#lembretes")
    aula = (request.form.get("lembrete_msg_aula") or "").strip() or LEMBRETE_MSG_AULA_DEFAULT
    mensalidade = (request.form.get("lembrete_msg_mensalidade") or "").strip() or LEMBRETE_MSG_MENSALIDADE_DEFAULT


    login = (request.form.get("lembrete_msg_login") or "").strip() or LEMBRETE_MSG_LOGIN_DEFAULT
    ok = _save_lembrete_templates(aula, mensalidade, login)
    flash("Textos dos lembretes salvos com sucesso." if ok else "Nao foi possivel salvar os textos.", "success" if ok else "error")
    return redirect(url_for("configuracoes") + "#lembretes")


def _registrar_decisao_de_cadastro(usuario_id: str, status: str) -> Dict[str, Any]:
\
\
\
\
\
\
\
\
\
\
\
\
\

    decisao: Dict[str, Any] = {
        "status_aprovacao": status,
        "aprovado_em": datetime.utcnow().isoformat(),
    }
    decidido_por = _to_uuid_or_none(_session_user().get("id"))
    if decidido_por:
        decisao["aprovado_por"] = decidido_por

    resultado = _update(TABLE_USUARIOS, usuario_id, decisao)
    for coluna in ("aprovado_por", "aprovado_em"):
        if not resultado["ok"] and _missing_column_error(resultado["error"], coluna):
            decisao.pop(coluna, None)
            resultado = _update(TABLE_USUARIOS, usuario_id, decisao)
    return resultado


@app.post("/configuracoes/usuarios/<usuario_id>/aprovar")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def aprovar_usuario_pendente(usuario_id: str):
    csrf_error = _require_csrf()
    if csrf_error:
        flash(csrf_error, "error")
        return redirect(url_for("configuracoes", aba="usuarios", status="pendente"))


    if not _current_user_can_approve_personal():
        flash("Somente um administrador pode aprovar cadastros.", "error")
        return redirect(url_for("configuracoes"))

    usuario_result = _select_one(TABLE_USUARIOS, usuario_id)
    usuario = usuario_result["data"] if usuario_result["ok"] else None
    if not usuario:
        flash("Cadastro pendente nao encontrado.", "error")
        return redirect(url_for("configuracoes", aba="usuarios", status="pendente"))

    if not _is_pending_personal_candidate(usuario):
        flash("Este cadastro nao esta pendente de aprovacao.", "error")
        return redirect(url_for("configuracoes", aba="usuarios", status="pendente"))

    result = _registrar_decisao_de_cadastro(usuario_id, APPROVAL_STATUS_APPROVED)
    if result["ok"]:
        flash("Cadastro aprovado. O personal ja pode acessar a plataforma.", "success")
    else:
        flash(_auth_write_error_message(result.get("error")), "error")
    return redirect(url_for("configuracoes", aba="usuarios", status="pendente"))


@app.post("/configuracoes/usuarios/<usuario_id>/rejeitar")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def rejeitar_usuario_pendente(usuario_id: str):
    csrf_error = _require_csrf()
    if csrf_error:
        flash(csrf_error, "error")
        return redirect(url_for("configuracoes", aba="usuarios", status="pendente"))

    if not _current_user_can_approve_personal():
        flash("Somente um administrador pode reprovar cadastros.", "error")
        return redirect(url_for("configuracoes"))

    usuario_result = _select_one(TABLE_USUARIOS, usuario_id)
    usuario = usuario_result["data"] if usuario_result["ok"] else None
    if not usuario:
        flash("Cadastro pendente nao encontrado.", "error")
        return redirect(url_for("configuracoes", aba="usuarios", status="pendente"))

    if not _is_pending_personal_candidate(usuario):
        flash("Este cadastro nao esta pendente de aprovacao.", "error")
        return redirect(url_for("configuracoes", aba="usuarios", status="pendente"))

    result = _registrar_decisao_de_cadastro(usuario_id, APPROVAL_STATUS_REJECTED)
    if result["ok"]:
        flash("Cadastro rejeitado. O personal nao tera acesso a plataforma.", "success")
    else:
        flash(_auth_write_error_message(result.get("error")), "error")
    return redirect(url_for("configuracoes", aba="usuarios", status="pendente"))


def _json_payload() -> Dict[str, Any]:
    payload = request.get_json(silent=True)
    return payload if isinstance(payload, dict) else {}


def _api_response(result: Dict[str, Any], *, success_status: int = 200):
    status = success_status if result["ok"] else 400
    return {"ok": result["ok"], "data": result["data"], "error": result["error"]}, status


def _api_create(table: str, payload: Dict[str, Any], required: Optional[List[str]] = None):
    missing = [field for field in (required or []) if not payload.get(field)]
    if missing:
        return {"ok": False, "data": None, "error": f"Campos obrigatorios ausentes: {', '.join(missing)}"}, 400
    return _api_response(_insert(table, payload), success_status=201)


def _api_update(table: str, row_id: str, payload: Dict[str, Any]):
    if not payload:
        return {"ok": False, "data": None, "error": "Envie ao menos um campo para atualizar."}, 400
    return _api_response(_update(table, row_id, payload))


def _api_delete(table: str, row_id: str):
    return _api_response(_delete(table, row_id))


def _only(payload: Dict[str, Any], allowed: List[str]) -> Dict[str, Any]:
    return {key: payload.get(key) for key in allowed if key in payload}


@app.get("/api/alunos")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def api_listar_alunos():
    return {"ok": True, "data": _students(), "error": None}


@app.post("/api/alunos")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def api_criar_aluno():
    payload = _json_payload()
    aluno = {
        "nome": payload.get("nome"),
        "email": payload.get("email"),
        "objetivo": payload.get("objetivo"),
        "data_nascimento": payload.get("data_nascimento"),
        "experiencias_anteriores": payload.get("experiencias_anteriores"),
        "restricoes_fisicas": payload.get("restricoes_fisicas"),


        "plano": payload.get("plano_id") or payload.get("plano"),

        "auth_user_id": _auth_user_id_para_banco(payload.get("auth_user_id")),
        STUDENT_OWNER_FIELD: _current_personal_id(),
    }


    if _sexo_normalizado(payload.get("sexo")):
        aluno["sexo"] = _sexo_normalizado(payload.get("sexo"))
    missing = [field for field in ("nome", "email") if not aluno.get(field)]
    if missing:
        return {"ok": False, "data": None, "error": f"Campos obrigatorios ausentes: {', '.join(missing)}"}, 400
    return _api_response(_insert_raw(TABLE_ALUNOS, aluno), success_status=201)


@app.get("/api/alunos/<aluno_id>")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def api_obter_aluno(aluno_id: str):
    aluno = _owned_student_or_none(aluno_id)
    if not aluno:
        return {"ok": False, "data": None, "error": "Aluno nao encontrado."}, 404
    return {"ok": True, "data": aluno, "error": None}, 200


@app.put("/api/alunos/<aluno_id>")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def api_atualizar_aluno(aluno_id: str):
    if not _owned_student_or_none(aluno_id):
        return {"ok": False, "data": None, "error": "Aluno nao encontrado."}, 404
    payload = _json_payload()
    campos = _only(
        payload,
        ["nome", "email", "objetivo", "data_nascimento", "sexo", "experiencias_anteriores", "restricoes_fisicas", "plano", "auth_user_id"],
    )
    if "sexo" in campos:
        campos["sexo"] = _sexo_normalizado(campos["sexo"])

    if "plano_id" in payload:
        campos["plano"] = payload.get("plano_id")
    if "auth_user_id" in campos:
        campos["auth_user_id"] = _auth_user_id_para_banco(campos["auth_user_id"])
    return _api_update(TABLE_ALUNOS, aluno_id, campos)


@app.delete("/api/alunos/<aluno_id>")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def api_excluir_aluno(aluno_id: str):
    aluno = _owned_student_or_none(aluno_id)
    if not aluno:
        return {"ok": False, "data": None, "error": "Aluno nao encontrado."}, 404
    _delete_student_children(aluno_id)
    resposta = _api_delete(TABLE_ALUNOS, aluno_id)
    _delete_student_login(aluno.get("email"))
    return resposta


@app.get("/api/treinos")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def api_listar_treinos():
    aluno_id = request.args.get("aluno_id") or None
    if aluno_id and not _owned_student_or_none(aluno_id):
        return {"ok": True, "data": [], "error": None}
    return {"ok": True, "data": _trainings(aluno_id), "error": None}


@app.post("/api/treinos")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def api_criar_treino():
    payload = _json_payload()
    aluno_id = payload.get("aluno_id")
    aluno = _owned_student_or_none(aluno_id)
    if not aluno:
        return {"ok": False, "data": None, "error": "Aluno nao encontrado."}, 404
    treino = {
        "descricao": payload.get("descricao") or payload.get("nome"),
        "aluno_id": aluno_id,
        "observacao": payload.get("observacao") or payload.get("observacoes") or payload.get("exercicios_raw"),
    }
    return _api_create(TABLE_TREINOS, treino, required=["descricao", "aluno_id"])


@app.get("/api/treinos/<treino_id>")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def api_obter_treino(treino_id: str):
    treino = next((item for item in _trainings() if item["id"] == treino_id), None)
    status = 200 if treino else 404
    return {"ok": bool(treino), "data": treino, "error": None if treino else "Treino nao encontrado."}, status


@app.put("/api/treinos/<treino_id>")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def api_atualizar_treino(treino_id: str):
    payload = _json_payload()
    if not next((item for item in _trainings() if item["id"] == treino_id), None):
        return {"ok": False, "data": None, "error": "Treino nao encontrado."}, 404
    if payload.get("aluno_id") and not _owned_student_or_none(payload.get("aluno_id")):
        return {"ok": False, "data": None, "error": "Aluno nao encontrado."}, 404
    mapped = {
        "descricao": payload.get("descricao") or payload.get("nome"),
        "aluno_id": payload.get("aluno_id"),
        "observacao": payload.get("observacao") or payload.get("observacoes") or payload.get("exercicios_raw"),
    }
    return _api_update(TABLE_TREINOS, treino_id, mapped)


@app.delete("/api/treinos/<treino_id>")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def api_excluir_treino(treino_id: str):
    if not next((item for item in _trainings() if item["id"] == treino_id), None):
        return {"ok": False, "data": None, "error": "Treino nao encontrado."}, 404
    return _api_delete(TABLE_TREINOS, treino_id)


@app.get("/api/agenda")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def api_listar_agenda():
    return {"ok": True, "data": _schedule_rows(), "error": None}


@app.get("/api/google-calendar/events")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def api_google_calendar_events():
    google_calendar = _google_calendar_context()
    if not google_calendar["enabled"]:
        return {
            "ok": False,
            "connected": False,
            "calendar_count": 0,
            "data": [],
            "error": google_calendar["error"],
        }, 503
    if not google_calendar["connected"]:
        return {
            "ok": False,
            "connected": False,
            "calendar_count": 0,
            "data": [],
            "error": google_calendar["error"] or "Google Calendar ainda nao conectado.",
        }, 200
    if google_calendar["error"]:
        return {
            "ok": False,
            "connected": True,
            "calendar_count": google_calendar["calendar_count"],
            "data": google_calendar["events"],
            "error": google_calendar["error"],
        }, 502
    return {
        "ok": True,
        "connected": True,
        "calendar_count": google_calendar["calendar_count"],
        "data": google_calendar["events"],
        "error": None,
    }


@app.post("/api/agenda")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def api_criar_agenda():
    payload = _json_payload()
    aluno_id = payload.get("aluno_id")
    status = _slug_status(payload.get("status") or ("disponivel" if not aluno_id else "agendado"))
    if status != "disponivel" and not _owned_student_or_none(aluno_id):
        return {"ok": False, "data": None, "error": "Aluno nao encontrado."}, 404
    dev_write_error = _dev_personal_write_error()
    if dev_write_error:
        app.logger.error(dev_write_error)
        return {"ok": False, "data": None, "error": dev_write_error}, 400
    titulo = payload.get("titulo") or ("Horario disponivel" if status == "disponivel" else "Aula")
    observacoes = payload.get("observacoes") or payload.get("observacao") or ""
    return _api_create(
        TABLE_AGENDA,
        {
            "profissional_id": _current_personal_id(),
            "data": payload.get("data") or str(payload.get("inicio") or "")[:10],
            "hora": payload.get("hora") or str(payload.get("inicio") or "")[11:16],
            "aluno_id": None if status == "disponivel" else aluno_id,
            "observacao": _build_agenda_observacao(titulo, observacoes, payload.get("termino_hora") or payload.get("termino")),
            "status": status,
        },
        required=["data", "hora"],
    )


@app.get("/api/agenda/<agenda_id>")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def api_obter_agenda(agenda_id: str):
    item = next((row for row in _schedule_rows() if row["id"] == agenda_id), None)
    status = 200 if item else 404
    return {"ok": bool(item), "data": item, "error": None if item else "Agenda nao encontrada."}, status


@app.put("/api/agenda/<agenda_id>")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def api_atualizar_agenda(agenda_id: str):
    payload = _json_payload()
    if not next((row for row in _schedule_rows() if row["id"] == agenda_id), None):
        return {"ok": False, "data": None, "error": "Agenda nao encontrada."}, 404
    status = _slug_status(payload.get("status"))
    if status != "disponivel" and payload.get("aluno_id") and not _owned_student_or_none(payload.get("aluno_id")):
        return {"ok": False, "data": None, "error": "Aluno nao encontrado."}, 404
    titulo = payload.get("titulo")
    observacoes = payload.get("observacoes") or payload.get("observacao")
    mapped = {
        "data": payload.get("data") or str(payload.get("inicio") or "")[:10],
        "hora": payload.get("hora") or str(payload.get("inicio") or "")[11:16],
        "aluno_id": None if status == "disponivel" else payload.get("aluno_id"),
        "status": payload.get("status"),
    }
    if titulo is not None or observacoes is not None or payload.get("termino_hora") is not None or payload.get("termino") is not None:
        mapped["observacao"] = _build_agenda_observacao(titulo or "", observacoes or "", payload.get("termino_hora") or payload.get("termino") or "")
    return _api_update(TABLE_AGENDA, agenda_id, mapped)


@app.delete("/api/agenda/<agenda_id>")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def api_excluir_agenda(agenda_id: str):
    if not next((row for row in _schedule_rows() if row["id"] == agenda_id), None):
        return {"ok": False, "data": None, "error": "Agenda nao encontrada."}, 404
    return _api_delete(TABLE_AGENDA, agenda_id)


@app.get("/api/avaliacoes")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def api_listar_avaliacoes():
    aluno_id = request.args.get("aluno_id") or None
    if aluno_id and not _owned_student_or_none(aluno_id):
        return {"ok": True, "data": [], "error": None}
    return {"ok": True, "data": _assessments(aluno_id), "error": None}


@app.post("/api/avaliacoes")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def api_criar_avaliacao():
    payload = _json_payload()
    aluno_id = payload.get("aluno_id")
    aluno = next((item for item in _students() if item["id"] == aluno_id), None)
    if not aluno:
        return {"ok": False, "data": None, "error": "Aluno nao encontrado."}, 404
    allowed_fields = [
        "data",
        "peso",
        "estatura",
        "idade",
        "observacao",
    ]
    avaliacao = {field: payload.get(field) for field in allowed_fields}
    avaliacao.update({"aluno_id": aluno_id, "observacao": payload.get("observacao") or payload.get("observacoes")})
    return _api_create(TABLE_AVALIACOES, avaliacao, required=["aluno_id"])


@app.get("/api/avaliacoes/<avaliacao_id>")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def api_obter_avaliacao(avaliacao_id: str):
    avaliacao = next((item for item in _assessments() if item["id"] == avaliacao_id), None)
    if not avaliacao:
        return {"ok": False, "data": None, "error": "Avaliacao nao encontrada."}, 404
    return {"ok": True, "data": avaliacao, "error": None}, 200


@app.put("/api/avaliacoes/<avaliacao_id>")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def api_atualizar_avaliacao(avaliacao_id: str):
    if not next((item for item in _assessments() if item["id"] == avaliacao_id), None):
        return {"ok": False, "data": None, "error": "Avaliacao nao encontrada."}, 404
    payload = _json_payload()
    if payload.get("aluno_id") and not _owned_student_or_none(payload.get("aluno_id")):
        return {"ok": False, "data": None, "error": "Aluno nao encontrado."}, 404
    return _api_update(TABLE_AVALIACOES, avaliacao_id, _only(payload, ["data", "idade", "peso", "estatura", "observacao", "aluno_id"]))


@app.delete("/api/avaliacoes/<avaliacao_id>")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def api_excluir_avaliacao(avaliacao_id: str):
    if not next((item for item in _assessments() if item["id"] == avaliacao_id), None):
        return {"ok": False, "data": None, "error": "Avaliacao nao encontrada."}, 404
    return _api_delete(TABLE_AVALIACOES, avaliacao_id)


def _wa_parse_dt(value: Any) -> Optional[datetime]:

    if not value:
        return None
    text = str(value).strip().replace("Z", "")
    if not text:
        return None

    text = re.sub(r"([+-]\d{2}:?\d{2})$", "", text).strip()
    for fmt in (
        "%Y-%m-%dT%H:%M:%S",
        "%Y-%m-%dT%H:%M",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
        "%Y-%m-%d",
    ):
        try:
            return datetime.strptime(text[: len(fmt) + 2] if "%S" in fmt else text[: len(fmt)], fmt)
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def _wa_quando_label(inicio: datetime, dias: int) -> str:
    if dias == 0:
        prefixo = "hoje"
    elif dias == 1:
        prefixo = "amanha"
    else:
        prefixo = f"em {dias} dias"
    return f"{prefixo} ({inicio.strftime('%d/%m')}) as {inicio.strftime('%H:%M')}"


def _lembretes_aulas_alvo(dias: Optional[int] = None) -> List[Dict[str, Any]]:

    if dias is None:
        dias = WHATSAPP_LEMBRETE_AULA_DIAS
    alvo = date.today() + timedelta(days=dias)
    alunos_por_id = {str(a.get("id")): a for a in _students()}
    resultado: List[Dict[str, Any]] = []
    for row in _schedule_rows():
        status = str(row.get("status_slug", "")).lower()
        if status in {"cancelado", "cancelada", "disponivel"}:
            continue
        if not str(row.get("aluno_id", "")).strip():
            continue
        inicio = _wa_parse_dt(row.get("inicio_iso"))
        if not inicio or inicio.date() != alvo:
            continue
        aluno = alunos_por_id.get(str(row.get("aluno_id", "")), {})
        nome = row.get("aluno_nome") or aluno.get("nome") or "aluno(a)"
        telefone = wa.normalizar_numero(aluno.get("telefone") or row.get("telefone"))
        resultado.append(
            {
                "nome": nome,
                "telefone": telefone,
                "sem_numero": not telefone,
                "quando": _wa_quando_label(inicio, dias),
                "titulo": row.get("titulo") or "Aula",
            }
        )
    return resultado


def _lembretes_mensalidades_alvo(dias: Optional[int] = None) -> List[Dict[str, Any]]:

    if dias is None:
        dias = WHATSAPP_LEMBRETE_MENSALIDADE_DIAS
    resultado: List[Dict[str, Any]] = []
    for aluno in _students():
        try:
            ctx = _student_financial_context(aluno)
        except Exception:
            app.logger.exception("Falha ao montar financeiro do aluno para lembrete")
            continue
        status = str(ctx.get("status_financeiro", "")).lower()
        prox = ctx.get("proximo_pagamento", {}) or {}
        dpv = prox.get("dias_para_vencer")
        incluir = status in {"pendente", "atrasado"}
        if not incluir and isinstance(dpv, int) and 0 <= dpv <= dias:
            incluir = True
        if not incluir:
            continue
        telefone = wa.normalizar_numero(aluno.get("telefone"))
        resultado.append(
            {
                "nome": aluno.get("nome") or "aluno(a)",
                "telefone": telefone,
                "sem_numero": not telefone,
                "valor": prox.get("valor") or ctx.get("plano_valor") or "",
                "vencimento": prox.get("vencimento") or "a definir",
                "status": status,
            }
        )
    return resultado


def _wa_enviar_lembretes_aulas(dias: Optional[int] = None) -> Dict[str, Any]:
    alvos = _lembretes_aulas_alvo(dias)
    enviados = falhas = sem_numero = 0
    erros: List[str] = []
    for item in alvos:
        if item["sem_numero"]:
            sem_numero += 1
            continue
        res = wa.enviar_lembrete_aula(item["telefone"], item["nome"], item["quando"], item["titulo"])
        if res["ok"]:
            enviados += 1
        else:
            falhas += 1
            erros.append(f"{item['nome']}: {res['error']}")
    return {"total": len(alvos), "enviados": enviados, "falhas": falhas, "sem_numero": sem_numero, "erros": erros}


def _wa_enviar_lembretes_mensalidades(dias: Optional[int] = None) -> Dict[str, Any]:
    alvos = _lembretes_mensalidades_alvo(dias)
    enviados = falhas = sem_numero = 0
    erros: List[str] = []
    for item in alvos:
        if item["sem_numero"]:
            sem_numero += 1
            continue
        res = wa.enviar_lembrete_mensalidade(item["telefone"], item["nome"], item["vencimento"], item["valor"])
        if res["ok"]:
            enviados += 1
        else:
            falhas += 1
            erros.append(f"{item['nome']}: {res['error']}")
    return {"total": len(alvos), "enviados": enviados, "falhas": falhas, "sem_numero": sem_numero, "erros": erros}


def _wa_resumo_flash(tipo_label: str, resumo: Dict[str, Any]) -> str:
    if resumo["total"] == 0:
        return f"Nenhum lembrete de {tipo_label} para enviar agora."
    partes = [f"{resumo['enviados']} lembrete(s) de {tipo_label} enviado(s)"]
    if resumo["sem_numero"]:
        partes.append(f"{resumo['sem_numero']} sem WhatsApp cadastrado")
    if resumo["falhas"]:
        partes.append(f"{resumo['falhas']} falha(s)")
    texto = ", ".join(partes) + "."
    if resumo["erros"]:
        texto += " Detalhes: " + "; ".join(resumo["erros"][:3])
    return texto


@app.post("/whatsapp/lembretes/aulas")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def whatsapp_lembretes_aulas():
    csrf_error = _require_csrf()
    if csrf_error:
        flash(csrf_error, "error")
        return redirect(url_for("agenda"))
    if not wa.whatsapp_configurado():
        flash("WhatsApp ainda nao configurado. Preencha WHATSAPP_TOKEN e WHATSAPP_PHONE_NUMBER_ID no .env.", "error")
        return redirect(url_for("agenda"))
    resumo = _wa_enviar_lembretes_aulas()
    flash(_wa_resumo_flash("aula", resumo), "success" if resumo["enviados"] else "info")
    return redirect(url_for("agenda"))


@app.post("/whatsapp/lembretes/mensalidades")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def whatsapp_lembretes_mensalidades():
    csrf_error = _require_csrf()
    if csrf_error:
        flash(csrf_error, "error")
        return redirect(url_for("financeiro"))
    if not wa.whatsapp_configurado():
        flash("WhatsApp ainda nao configurado. Preencha WHATSAPP_TOKEN e WHATSAPP_PHONE_NUMBER_ID no .env.", "error")
        return redirect(url_for("financeiro"))
    resumo = _wa_enviar_lembretes_mensalidades()
    flash(_wa_resumo_flash("mensalidade", resumo), "success" if resumo["enviados"] else "info")
    return redirect(url_for("financeiro"))


@app.route("/api/whatsapp/lembretes", methods=["GET", "POST"])
def api_whatsapp_lembretes():
\
\
\
\
\

    token = wa.cron_token()
    fornecido = (
        request.args.get("token")
        or request.headers.get("X-Cron-Token", "")
        or (request.get_json(silent=True) or {}).get("token", "")
    )
    if not token or fornecido != token:
        return {"ok": False, "error": "Token invalido ou nao configurado."}, 401
    if not wa.whatsapp_configurado():
        return {"ok": False, "error": "WhatsApp nao configurado no servidor."}, 503
    tipo = (request.args.get("tipo") or "todos").strip().lower()
    data: Dict[str, Any] = {}
    if tipo in {"aulas", "todos"}:
        data["aulas"] = _wa_enviar_lembretes_aulas()
    if tipo in {"mensalidades", "todos"}:
        data["mensalidades"] = _wa_enviar_lembretes_mensalidades()
    if not data:
        return {"ok": False, "error": "Tipo invalido. Use aulas, mensalidades ou todos."}, 400
    return {"ok": True, "data": data, "error": None}, 200


@app.route("/conectar-whatsapp")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def conectar_whatsapp():
\

    ctx = _common_brand_context()
    ctx.update(
        {
            "page_title": "Conectar WhatsApp",
            "fb_app_id": wa.fb_app_id(),
            "fb_config_id": wa.fb_config_id(),
            "fb_api_version": wa.api_version(),
            "fb_embedded_configurado": wa.fb_embedded_configurado(),
            "whatsapp_configurado": wa.whatsapp_configurado(),
        }
    )
    return render_template("conectar_whatsapp.html", **ctx)


@app.post("/whatsapp/conectar/callback")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def whatsapp_conectar_callback():
\
\

    csrf_error = _require_csrf()
    if csrf_error:
        return {"ok": False, "error": csrf_error}, 400
    code = (request.form.get("code") or "").strip()
    phone_number_id = (request.form.get("phone_number_id") or "").strip()
    waba_id = (request.form.get("waba_id") or "").strip()
    if not code or not phone_number_id:
        return {"ok": False, "error": "Faltou o code ou o phone_number_id do Embedded Signup."}, 400

    troca = wa.trocar_code_por_token(code)
    if not troca.get("ok"):
        return {"ok": False, "error": f"Falha ao trocar o code por token: {troca.get('error')}"}, 502
    token = (troca.get("data") or {}).get("access_token", "")
    if not token:
        return {"ok": False, "error": "A Meta nao retornou um access_token na troca do code."}, 502

    assinatura = wa.assinar_app_na_waba(waba_id, token) if waba_id else {"ok": False, "error": "waba_id ausente"}
    registro = wa.registrar_numero(phone_number_id, token)

    app.logger.info(
        "WhatsApp conectado (coexistencia): phone_number_id=%s waba_id=%s registro_ok=%s",
        phone_number_id, waba_id, registro.get("ok"),
    )
    return {
        "ok": True,
        "phone_number_id": phone_number_id,
        "waba_id": waba_id,
        "access_token": token,
        "assinatura": assinatura,
        "registro": registro,
    }, 200


LEMBRETE_TEMPLATES_FILE = DATA_DIR / "lembrete_templates.json"
LEMBRETE_MSG_AULA_DEFAULT = "Ola {nome}! Passando para lembrar da sua {titulo} {quando}. Nos vemos la!"
LEMBRETE_MSG_MENSALIDADE_DEFAULT = "Ola {nome}! Passando para lembrar da sua mensalidade de {valor} (vencimento {vencimento}). Qualquer duvida, e so chamar!"
LEMBRETE_MSG_LOGIN_DEFAULT = (
    "Ola {nome}! Seu acesso ao CONFIE Personal esta pronto.\n\n"
    "Site: {site}\n"
    "E-mail: {email}\n"
    "Senha: {senha}\n\n"
    "Recomendo trocar a senha depois do primeiro acesso. Qualquer duvida, e so chamar!"
)


def _load_lembrete_templates() -> Dict[str, str]:
\

    aula = LEMBRETE_MSG_AULA_DEFAULT
    mensalidade = LEMBRETE_MSG_MENSALIDADE_DEFAULT
    login = LEMBRETE_MSG_LOGIN_DEFAULT
    try:
        if LEMBRETE_TEMPLATES_FILE.exists():
            data = json.loads(LEMBRETE_TEMPLATES_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                aula = (str(data.get("aula") or "").strip()) or aula
                mensalidade = (str(data.get("mensalidade") or "").strip()) or mensalidade
                login = (str(data.get("login") or "").strip()) or login
    except (OSError, json.JSONDecodeError) as exc:
        app.logger.warning("Nao foi possivel ler os textos de lembrete: %s", exc)
    return {"aula": aula, "mensalidade": mensalidade, "login": login}


def _save_lembrete_templates(aula: str, mensalidade: str, login: str = "") -> bool:

    try:
        LEMBRETE_TEMPLATES_FILE.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "aula": (aula or "").strip(),
            "mensalidade": (mensalidade or "").strip(),
            "login": (login or "").strip() or LEMBRETE_MSG_LOGIN_DEFAULT,
        }
        LEMBRETE_TEMPLATES_FILE.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return True
    except OSError as exc:
        app.logger.warning("Nao foi possivel salvar os textos de lembrete: %s", exc)
        return False


LANDING_CONFIG_FILE = DATA_DIR / "landing_config.json"
LANDING_CONFIG_DEFAULTS: Dict[str, Any] = {
    "nome_marca": BRAND_NAME or "CONFIE Personal",
    "titulo_topo": "Transforme",
    "titulo_destaque": "seu treino",
    "subtitulo": "Plataforma completa para Personal Trainers gerenciarem alunos, treinos e agendas em um só lugar",
    "botao_principal": "Começar agora",
    "botao_secundario": "Entrar",
    "apresentacao_rotulo": "Apresentação",
    "apresentacao_nome": "Equipe Confie",
    "apresentacao_resumo": "Treinamento individualizado para cada objetivo.",
    "especialidades": "Musculação e condicionamento físico",
    "formacao_atual": "Educação Física",
    "apresentacao_texto": "Acompanhe seus treinos e registre sua evolução.",
    "cta_titulo": "Pronto para transformar seus treinos?",
    "rodape": "© 2026 CONFIE Personal. Todos os direitos reservados.",
    "mostrar_apresentacao": True,
    "mostrar_planos": True,
    "mostrar_recursos": True,
}


LANDING_CAMPOS_OPCIONAIS = {"apresentacao_rotulo", "apresentacao_resumo", "apresentacao_texto", "especialidades", "formacao_atual"}
LANDING_CAMPOS_BOOLEANOS = {"mostrar_apresentacao", "mostrar_planos", "mostrar_recursos"}


def _landing_valor(campo: str, valor: Any) -> Any:
    if campo in LANDING_CAMPOS_BOOLEANOS:
        return bool(valor)
    texto = str(valor or "").strip()
    if texto or campo in LANDING_CAMPOS_OPCIONAIS:
        return texto
    return LANDING_CONFIG_DEFAULTS[campo]


def _landing_config_from_form(form: Any) -> Dict[str, Any]:
    return {
        campo: _landing_valor(campo, form.get(campo) == "on" if campo in LANDING_CAMPOS_BOOLEANOS else form.get(campo))
        for campo in LANDING_CONFIG_DEFAULTS
    }


def _load_landing_config() -> Dict[str, Any]:

    config = dict(LANDING_CONFIG_DEFAULTS)
    try:
        if LANDING_CONFIG_FILE.exists():
            data = json.loads(LANDING_CONFIG_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                for campo in LANDING_CONFIG_DEFAULTS:
                    if campo in data:
                        config[campo] = _landing_valor(campo, data[campo])
    except (OSError, json.JSONDecodeError) as exc:
        app.logger.warning("Nao foi possivel ler os textos da pagina inicial: %s", exc)
    return config


def _save_landing_config(config: Dict[str, Any]) -> bool:
    try:
        LANDING_CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
        payload = {campo: _landing_valor(campo, config.get(campo)) for campo in LANDING_CONFIG_DEFAULTS}
        LANDING_CONFIG_FILE.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return True
    except OSError as exc:
        app.logger.warning("Nao foi possivel salvar os textos da pagina inicial: %s", exc)
        return False


def _paragrafos_do_texto(texto: Any) -> List[str]:

    return [linha.strip() for linha in str(texto or "").splitlines() if linha.strip()]


def _aplicar_template_lembrete(template: str, **valores: Any) -> str:
\

    texto = template or ""
    for chave, valor in valores.items():
        texto = texto.replace("{" + chave + "}", str(valor))
    return " ".join(texto.split()).strip()


def _lembrete_mensalidade_personalizado() -> str:
\
\
\
\
\
\

    atual = (_load_lembrete_templates()["mensalidade"] or "").strip()
    return "" if atual == LEMBRETE_MSG_MENSALIDADE_DEFAULT.strip() else atual


def _aplicar_template_login(template: str, **valores: Any) -> str:
\
\

    texto = template or ""
    for chave, valor in valores.items():
        texto = texto.replace("{" + chave + "}", str(valor))
    linhas = [" ".join(linha.split()) for linha in texto.splitlines()]
    return "\n".join(linhas).strip()


def _fmt_valor_lembrete(valor: Any) -> str:

    if valor in (None, ""):
        return ""
    if isinstance(valor, (int, float)):
        return f"R$ {valor:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    texto = str(valor).strip()
    return texto


def _lembretes_wa_aulas(dias_aula: Optional[int] = None) -> List[Dict[str, Any]]:
\

    template = _load_lembrete_templates()["aula"]
    itens_aulas: List[Dict[str, Any]] = []
    for a in _lembretes_aulas_alvo(dias_aula):
        texto = _aplicar_template_lembrete(
            template,
            nome=a.get("nome") or "aluno(a)",
            titulo=a.get("titulo") or "aula",
            quando=a.get("quando") or "",
        )
        itens_aulas.append({**a, "texto": texto, "link": wa.link_click_to_chat(a["telefone"], texto) if a["telefone"] else ""})
    itens_aulas.sort(key=lambda x: bool(x.get("sem_numero")))
    return itens_aulas


def _lembretes_wa_mensalidades(dias: Optional[int] = None) -> List[Dict[str, Any]]:
\

    template = _load_lembrete_templates()["mensalidade"]
    itens_mens: List[Dict[str, Any]] = []
    for m in _lembretes_mensalidades_alvo(dias):
        valor_str = _fmt_valor_lembrete(m.get("valor")) or "a combinar"
        texto = _aplicar_template_lembrete(
            template,
            nome=m.get("nome") or "aluno(a)",
            valor=valor_str,
            vencimento=m.get("vencimento") or "a definir",
        )
        itens_mens.append({**m, "texto": texto, "link": wa.link_click_to_chat(m["telefone"], texto) if m["telefone"] else ""})
    itens_mens.sort(key=lambda x: bool(x.get("sem_numero")))
    return itens_mens


@app.route("/lembretes-whatsapp")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def lembretes_whatsapp_manual():
\

    dias_aula = request.args.get("dias_aula", type=int)
    itens_aulas = _lembretes_wa_aulas(dias_aula)
    itens_mens = _lembretes_wa_mensalidades()

    ctx = _personal_context("lembretes")
    ctx.update(
        {
            "page_title": "Lembretes por WhatsApp",
            "aulas": itens_aulas,
            "mensalidades": itens_mens,
        }
    )
    return render_template("lembretes_whatsapp.html", **ctx)


@app.get("/agenda/lembretes.json")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def agenda_lembretes_json():
\

    try:
        dias_aula = request.args.get("dias_aula", type=int)
        itens = [
            {
                "nome": a.get("nome") or "aluno(a)",
                "meta": f"{a.get('titulo') or 'Aula'} · {a.get('quando') or ''}".strip(" ·"),
                "link": a.get("link") or "",
                "sem_numero": bool(a.get("sem_numero")),
            }
            for a in _lembretes_wa_aulas(dias_aula)
        ]
        return {"ok": True, "itens": itens}, 200
    except Exception as exc:
        app.logger.exception("Falha ao montar lembretes de aula (JSON)")
        return {"ok": False, "error": str(exc), "itens": []}, 200


@app.get("/financeiro/lembretes.json")
@login_required
@role_required("Personal Trainer", "Admin", "Professor")
def financeiro_lembretes_json():
\

    def _meta(m: Dict[str, Any]) -> str:
        st = str(m.get("status") or "")
        if st == "atrasado":
            label = "⚠️ Atrasada"
        elif st == "pendente":
            label = "Pendente"
        else:
            label = "A vencer"
        venc = m.get("vencimento") or ""
        return f"{label} · vence {venc}".strip(" ·")
    try:
        itens = [
            {
                "nome": m.get("nome") or "aluno(a)",
                "meta": _meta(m),
                "link": m.get("link") or "",
                "sem_numero": bool(m.get("sem_numero")),
            }
            for m in _lembretes_wa_mensalidades()
        ]
        return {"ok": True, "itens": itens}, 200
    except Exception as exc:
        app.logger.exception("Falha ao montar lembretes de mensalidade (JSON)")
        return {"ok": False, "error": str(exc), "itens": []}, 200


_EMAIL_REMINDER_THREAD_STARTED = False


def _load_sent_email_reminders() -> Dict[str, Any]:
    if not EMAIL_REMINDER_SENT_FILE.exists():
        return {}
    try:
        data = json.loads(EMAIL_REMINDER_SENT_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError) as exc:
        app.logger.warning("Nao foi possivel ler lembretes enviados: %s", exc)
        return {}


def _save_sent_email_reminders(data: Dict[str, Any]) -> None:
    try:
        EMAIL_REMINDER_SENT_FILE.parent.mkdir(parents=True, exist_ok=True)
        EMAIL_REMINDER_SENT_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError as exc:
        app.logger.warning("Nao foi possivel registrar lembrete enviado: %s", exc)


def _send_due_schedule_reminders() -> None:


    target_date = (_hoje_local() + timedelta(days=EMAIL_REMINDER_LOOKAHEAD_DAYS)).isoformat()
    sent = _load_sent_email_reminders()
    alunos_lista = _students_for_background_jobs()
    alunos = {str(aluno.get("id", "")): aluno for aluno in alunos_lista}
    changed = False
    for compromisso in _schedule_rows_for_background_jobs(alunos_lista):
        if str(_first(compromisso, "data", default="")) != target_date:
            continue
        if str(compromisso.get("status_classe") or compromisso.get("status") or "").lower() not in {"agendado", "confirmado", "pendente"}:
            continue
        aluno = alunos.get(str(compromisso.get("aluno_id", "")))
        if not aluno or not aluno.get("email"):
            continue
        reminder_key = f"{target_date}:{compromisso.get('id')}"
        if sent.get(reminder_key):
            continue
        result = _send_schedule_reminder_email(aluno, compromisso)
        if result.get("ok"):
            sent[reminder_key] = datetime.utcnow().isoformat()
            changed = True
        else:
            app.logger.warning("Lembrete de aula nao enviado: %s", result.get("error") or result)
    if changed:
        _save_sent_email_reminders(sent)


def _payment_due_date(row: Dict[str, Any], student_plans: Optional[List[Dict[str, Any]]] = None) -> Optional[date]:
    explicit_due_date = _parse_date_value(_first(row, "data_vencimento", "vencimento", "due_date", default=""))
    if explicit_due_date:
        return explicit_due_date
    base_date = _parse_date_value(_first(row, "data_parcela", "created_at", default=""))
    if not base_date:
        return None
    plans = student_plans or []
    if not plans:
        return base_date
    try:
        duration_days = max(1, int(_first(plans[0], "duracao_dias", default=30) or 30))
    except (TypeError, ValueError):
        duration_days = 30
    return base_date + timedelta(days=duration_days)


def _send_overdue_payment_reminders() -> None:
    today = _hoje_local()
    sent = _load_sent_email_reminders()
    _, payment_rows = _payment_rows_from_table()
    alunos_lista = _students_for_background_jobs()
    alunos = {str(aluno.get("id", "")): aluno for aluno in alunos_lista}
    planos_por_aluno = {row["id"]: row["planos"] for row in _student_plan_rows(alunos_lista, _plans_for_background_jobs())}
    changed = False
    for row in payment_rows:
        status = _payment_status_slug(_first(row, "status_parcela", "status", "status_pagamento", default="pendente"))
        if status != "pendente":
            continue
        aluno_id = str(_first(row, "aluno_id", default=""))
        due_date = _payment_due_date(row, planos_por_aluno.get(aluno_id, []))
        if not due_date or due_date >= today:
            continue
        aluno = alunos.get(aluno_id, {})
        recipient = {
            **aluno,
            "email": _first(aluno, "email", default=_first(row, "email", default="")),
            "nome": _first(aluno, "nome", default=_first(row, "aluno_nome", default="Aluno")),
        }
        if not recipient.get("email"):
            continue
        reminder_key = f"overdue-payment:{row.get('id') or aluno_id}:{due_date.isoformat()}"
        if sent.get(reminder_key):
            continue
        pagamento = {**row, "data_vencimento": due_date.isoformat()}
        if _notify_overdue_payment_safely(recipient, pagamento):
            sent[reminder_key] = datetime.utcnow().isoformat()
            changed = True
    if changed:
        _save_sent_email_reminders(sent)


def _email_reminder_scheduler_loop() -> None:
    while True:
        with app.app_context():
            try:
                _send_due_schedule_reminders()
                _send_overdue_payment_reminders()
            except Exception as exc:
                app.logger.warning("Falha no scheduler de lembretes por email: %s", exc)
        time.sleep(max(60, EMAIL_REMINDER_INTERVAL_SECONDS))


def _start_email_reminder_scheduler() -> None:
    global _EMAIL_REMINDER_THREAD_STARTED
    enabled = os.getenv("EMAIL_REMINDER_SCHEDULER_ENABLED", "1").strip().lower() in {"1", "true", "yes", "on"}
    if not enabled or _EMAIL_REMINDER_THREAD_STARTED:
        return
    thread = threading.Thread(target=_email_reminder_scheduler_loop, name="email-reminder-scheduler", daemon=True)
    thread.start()
    _EMAIL_REMINDER_THREAD_STARTED = True


_start_email_reminder_scheduler()


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=DEFAULT_PORT, debug=True)
