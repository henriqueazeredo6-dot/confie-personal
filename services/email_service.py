import json
import os
from html import escape
from typing import Any, Dict, Iterable, Optional
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


RESEND_API_URL = "https://api.resend.com/emails"


class EmailDeliveryError(RuntimeError):
    pass


def _recipients(to: Any) -> list[str]:
    if isinstance(to, str):
        values = [to]
    elif isinstance(to, Iterable):
        values = [str(item) for item in to]
    else:
        values = []
    return [value.strip() for value in values if value and value.strip()]


def render_email_html(title: str, body: str, action_text: str = "", action_url: str = "") -> str:
    safe_title = escape(title)
    paragraphs = "".join(f"<p>{escape(line)}</p>" for line in body.splitlines() if line.strip())
    action = ""
    if action_text and action_url:
        action = (
            '<p style="margin:28px 0;">'
            f'<a href="{escape(action_url, quote=True)}" '
            'style="background:#111827;border-radius:6px;color:#ffffff;display:inline-block;'
            'font-weight:700;padding:12px 18px;text-decoration:none;">'
            f"{escape(action_text)}</a></p>"
        )
    return f"""<!doctype html>
<html lang="pt-BR">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{safe_title}</title>
</head>
<body style="margin:0;background:#f4f6f8;color:#111827;font-family:Arial,sans-serif;">
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="background:#f4f6f8;padding:24px 12px;">
    <tr>
      <td align="center">
        <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="background:#ffffff;border:1px solid #e5e7eb;border-radius:8px;max-width:560px;padding:28px;">
          <tr>
            <td>
              <h1 style="font-size:22px;line-height:1.3;margin:0 0 18px;">{safe_title}</h1>
              <div style="font-size:15px;line-height:1.6;">{paragraphs}</div>
              {action}
              <p style="color:#6b7280;font-size:12px;line-height:1.5;margin-top:28px;">CONFIE Personal</p>
            </td>
          </tr>
        </table>
      </td>
    </tr>
  </table>
</body>
</html>"""


def send_email(
    to: Any,
    subject: str,
    html: str,
    *,
    text: str = "",
    from_email: Optional[str] = None,
    dry_run: bool = False,
) -> Dict[str, Any]:
    api_key = os.getenv("RESEND_API_KEY", "").strip()
    sender = (from_email or os.getenv("RESEND_FROM_EMAIL", "")).strip()
    recipients = _recipients(to)

    if not recipients:
        return {"ok": False, "skipped": True, "error": "Nenhum destinatario informado."}
    if dry_run or os.getenv("RESEND_EMAIL_DRY_RUN", "").strip().lower() in {"1", "true", "yes", "on"}:
        return {"ok": True, "dry_run": True, "to": recipients, "subject": subject}
    if not api_key or not sender:
        return {"ok": False, "skipped": True, "error": "Resend nao configurado."}

    payload = {
        "from": sender,
        "to": recipients,
        "subject": subject,
        "html": html,
    }
    if text:
        payload["text"] = text

    try:
        import resend

        resend.api_key = api_key
        data = resend.Emails.send(payload)
        return {"ok": True, "status": 200, "data": data}
    except ImportError:
        pass
    except Exception as exc:
        raise EmailDeliveryError(f"Resend SDK falhou: {exc}") from exc

    request = Request(
        RESEND_API_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urlopen(request, timeout=12) as response:
            response_body = response.read().decode("utf-8")
            data = json.loads(response_body) if response_body else {}
            return {"ok": 200 <= response.status < 300, "status": response.status, "data": data}
    except HTTPError as exc:
        details = exc.read().decode("utf-8", errors="replace")
        raise EmailDeliveryError(f"Resend retornou HTTP {exc.code}: {details}") from exc
    except URLError as exc:
        raise EmailDeliveryError(f"Nao foi possivel conectar ao Resend: {exc.reason}") from exc
