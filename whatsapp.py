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


from __future__ import annotations

import json
import os
import re
import logging
from typing import Any, Dict, List, Optional
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

logger = logging.getLogger("confie.whatsapp")

GRAPH_BASE = "https://graph.facebook.com"


def _env(name: str, default: str = "") -> str:
    return (os.getenv(name, default) or "").strip()


def api_version() -> str:
    return _env("WHATSAPP_API_VERSION", "v21.0") or "v21.0"


def default_country() -> str:
    return re.sub(r"\D", "", _env("WHATSAPP_DEFAULT_COUNTRY", "55")) or "55"


def template_lang() -> str:
    return _env("WHATSAPP_TEMPLATE_LANG", "pt_BR") or "pt_BR"


def template_aula() -> str:
    return _env("WHATSAPP_TEMPLATE_AULA", "lembrete_aula") or "lembrete_aula"


def template_mensalidade() -> str:
    return _env("WHATSAPP_TEMPLATE_MENSALIDADE", "lembrete_mensalidade") or "lembrete_mensalidade"


def personal_whatsapp() -> str:

    return normalizar_numero(_env("PERSONAL_WHATSAPP"))


def cron_token() -> str:
    return _env("WHATSAPP_CRON_TOKEN")


def whatsapp_configurado() -> bool:

    return bool(_env("WHATSAPP_TOKEN") and _env("WHATSAPP_PHONE_NUMBER_ID"))


def normalizar_numero(telefone: Any) -> str:
\
\
\
\
\

    if not telefone:
        return ""
    raw = str(telefone).strip()
    tem_mais = raw.startswith("+")
    digitos = re.sub(r"\D", "", raw)
    if not digitos:
        return ""

    ddi = default_country()


    if tem_mais:
        return digitos


    if digitos.startswith(ddi) and len(digitos) >= len(ddi) + 10:
        return digitos


    if len(digitos) in (10, 11):
        return ddi + digitos


    if len(digitos) < 10:
        return ""


    return digitos


def link_click_to_chat(numero: Any, texto: str = "") -> str:

    destino = normalizar_numero(numero)
    if not destino:
        return ""
    url = f"https://wa.me/{destino}"
    if texto:
        url += f"?text={quote(texto)}"
    return url


def _post(payload: Dict[str, Any]) -> Dict[str, Any]:
    token = _env("WHATSAPP_TOKEN")
    phone_number_id = _env("WHATSAPP_PHONE_NUMBER_ID")
    if not token or not phone_number_id:
        return {"ok": False, "error": "WhatsApp nao configurado (defina WHATSAPP_TOKEN e WHATSAPP_PHONE_NUMBER_ID)."}

    url = f"{GRAPH_BASE}/{api_version()}/{phone_number_id}/messages"
    data = json.dumps(payload).encode("utf-8")
    req = Request(url, data=data, method="POST")
    req.add_header("Authorization", f"Bearer {token}")
    req.add_header("Content-Type", "application/json")
    try:
        with urlopen(req, timeout=25) as resp:
            body = resp.read().decode("utf-8", "ignore")
            parsed = json.loads(body) if body else {}
            return {"ok": True, "error": "", "data": parsed}
    except HTTPError as exc:
        detalhe = ""
        try:
            detalhe = exc.read().decode("utf-8", "ignore")
            erro_json = json.loads(detalhe)
            detalhe = erro_json.get("error", {}).get("message", detalhe)
        except Exception:
            pass
        logger.warning("Falha WhatsApp (HTTP %s): %s", exc.code, detalhe)
        return {"ok": False, "error": f"WhatsApp API {exc.code}: {detalhe or exc.reason}"}
    except URLError as exc:
        logger.warning("Falha de rede ao chamar WhatsApp: %s", exc)
        return {"ok": False, "error": f"Falha de rede ao contatar o WhatsApp: {exc.reason}"}
    except Exception as exc:
        logger.exception("Erro inesperado no envio de WhatsApp")
        return {"ok": False, "error": str(exc)}


def enviar_texto(numero: Any, texto: str) -> Dict[str, Any]:

    destino = normalizar_numero(numero)
    if not destino:
        return {"ok": False, "error": "Numero de telefone invalido ou ausente."}
    payload = {
        "messaging_product": "whatsapp",
        "to": destino,
        "type": "text",
        "text": {"preview_url": False, "body": texto},
    }
    return _post(payload)


def enviar_template(
    numero: Any,
    template: str,
    parametros: Optional[List[str]] = None,
    lang: Optional[str] = None,
) -> Dict[str, Any]:
\
\
\
\

    destino = normalizar_numero(numero)
    if not destino:
        return {"ok": False, "error": "Numero de telefone invalido ou ausente."}

    componentes: List[Dict[str, Any]] = []
    if parametros:
        componentes.append(
            {
                "type": "body",
                "parameters": [{"type": "text", "text": str(p)} for p in parametros],
            }
        )

    payload = {
        "messaging_product": "whatsapp",
        "to": destino,
        "type": "template",
        "template": {
            "name": template,
            "language": {"code": lang or template_lang()},
            "components": componentes,
        },
    }
    return _post(payload)


def enviar_lembrete_aula(numero: Any, nome_aluno: str, quando: str, extra: str = "") -> Dict[str, Any]:
\
\
\
\
\
\

    return enviar_template(
        numero,
        template_aula(),
        parametros=[nome_aluno or "aluno(a)", quando or "", extra or "Nos vemos la!"],
    )


def enviar_lembrete_mensalidade(numero: Any, nome_aluno: str, vencimento: str, valor: str) -> Dict[str, Any]:
\
\
\
\
\

    return enviar_template(
        numero,
        template_mensalidade(),
        parametros=[nome_aluno or "aluno(a)", valor or "", vencimento or ""],
    )


def fb_app_id() -> str:
    return _env("FACEBOOK_APP_ID")


def fb_app_secret() -> str:
    return _env("FACEBOOK_APP_SECRET")


def fb_config_id() -> str:
    return _env("FACEBOOK_CONFIG_ID")


def fb_embedded_configurado() -> bool:

    return bool(fb_app_id() and fb_app_secret() and fb_config_id())


def _graph_get(path: str, params: Dict[str, Any]) -> Dict[str, Any]:
    url = f"{GRAPH_BASE}/{api_version()}/{path}?{urlencode(params)}"
    req = Request(url, method="GET")
    try:
        with urlopen(req, timeout=25) as resp:
            body = resp.read().decode("utf-8", "ignore")
            return {"ok": True, "error": "", "data": json.loads(body) if body else {}}
    except HTTPError as exc:
        detalhe = _extrair_erro(exc)
        logger.warning("Falha Graph GET %s (HTTP %s): %s", path, exc.code, detalhe)
        return {"ok": False, "error": f"Graph API {exc.code}: {detalhe or exc.reason}"}
    except URLError as exc:
        return {"ok": False, "error": f"Falha de rede: {exc.reason}"}
    except Exception as exc:
        logger.exception("Erro inesperado no Graph GET")
        return {"ok": False, "error": str(exc)}


def _graph_post(path: str, token: str, payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    url = f"{GRAPH_BASE}/{api_version()}/{path}"
    data = json.dumps(payload or {}).encode("utf-8")
    req = Request(url, data=data, method="POST")
    req.add_header("Authorization", f"Bearer {token}")
    req.add_header("Content-Type", "application/json")
    try:
        with urlopen(req, timeout=25) as resp:
            body = resp.read().decode("utf-8", "ignore")
            return {"ok": True, "error": "", "data": json.loads(body) if body else {}}
    except HTTPError as exc:
        detalhe = _extrair_erro(exc)
        logger.warning("Falha Graph POST %s (HTTP %s): %s", path, exc.code, detalhe)
        return {"ok": False, "error": f"Graph API {exc.code}: {detalhe or exc.reason}"}
    except URLError as exc:
        return {"ok": False, "error": f"Falha de rede: {exc.reason}"}
    except Exception as exc:
        logger.exception("Erro inesperado no Graph POST")
        return {"ok": False, "error": str(exc)}


def _extrair_erro(exc: HTTPError) -> str:
    try:
        detalhe = exc.read().decode("utf-8", "ignore")
        erro_json = json.loads(detalhe)
        return erro_json.get("error", {}).get("message", detalhe)
    except Exception:
        return ""


def trocar_code_por_token(code: str) -> Dict[str, Any]:

    if not fb_embedded_configurado():
        return {"ok": False, "error": "Faltam FACEBOOK_APP_ID / FACEBOOK_APP_SECRET / FACEBOOK_CONFIG_ID no .env."}
    return _graph_get(
        "oauth/access_token",
        {"client_id": fb_app_id(), "client_secret": fb_app_secret(), "code": code},
    )


def assinar_app_na_waba(waba_id: str, token: str) -> Dict[str, Any]:

    if not waba_id:
        return {"ok": False, "error": "waba_id ausente."}
    return _graph_post(f"{waba_id}/subscribed_apps", token, {})


def registrar_numero(phone_number_id: str, token: str) -> Dict[str, Any]:

    if not phone_number_id:
        return {"ok": False, "error": "phone_number_id ausente."}
    return _graph_post(f"{phone_number_id}/register", token, {"messaging_product": "whatsapp"})
