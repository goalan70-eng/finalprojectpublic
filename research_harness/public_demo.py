"""Explicit HTTPS-only deployment behind the bundled reverse proxy."""
import os
from pathlib import Path
import re


def hostname(value):
    """A single DNS name. Ports, aliases, wildcard hosts and URL components are not accepted."""
    if (not isinstance(value, str) or len(value) > 253 or "." not in value
            or not re.fullmatch(r"[a-z]{2,63}", value.split(".")[-1])
            or any(not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                   for label in value.split("."))):
        raise ValueError("Set a single lowercase DNS name for the HTTPS site")
    return value


def validate(args):
    site = getattr(args, "public_host", None)
    if site is None:
        return None
    hostname(site)
    if not (args.guest_root and args.ui_dir and args.entry_lock and args.guest_chat_switch
            and args.reader_setup and args.bind_host == "0.0.0.0"):
        raise ValueError("The public demo requires a locked guest UI with connection setup")
    if args.guest_chat not in (None, "azure", "openai"):
        raise ValueError("Only Azure OpenAI or OpenAI can supply the hosted demo key")
    if args.reader_total_tokens is None or args.reader_total_tokens <= 0:
        raise ValueError("Set a positive total token budget for the public demo")
    return site


def secret(name):
    path = Path(os.environ.get(name, ""))
    if not path.is_absolute() or not path.is_file() or path.stat().st_size > 2048:
        raise ValueError(f"Set {name} to a readable secret file")
    value = path.read_text(encoding="utf-8").rstrip("\r\n")
    if not value or not value.isprintable() or value != value.strip():
        raise ValueError(f"Invalid secret in {name}")
    return value


def managed_reader(args):
    """Read the operator's credential without adding it to process or child environments."""
    from . import azure_openai, model_clients
    from .guest_chat import GuestReader

    key = secret("AKASHA_DEMO_KEY_FILE")
    if not re.fullmatch(r"[\x21-\x7e]{20,400}", key):
        raise ValueError("Invalid hosted demo key")
    if args.guest_chat == "azure":
        driver = azure_openai.from_environment(effort=args.reader_effort, environ={
            "AZURE_OPENAI_API_KEY": key,
            "AZURE_OPENAI_ENDPOINT": os.environ.get("AZURE_OPENAI_ENDPOINT"),
            "AZURE_OPENAI_DEPLOYMENT": os.environ.get("AZURE_OPENAI_DEPLOYMENT"),
            "AZURE_OPENAI_PROFILE": os.environ.get("AZURE_OPENAI_PROFILE", "default"),
        })
    else:
        driver = model_clients.with_key("openai", key, effort=args.reader_effort)
    return GuestReader.from_driver(args.guest_chat, driver)


def accepts(handler, site):
    """Caddy owns TLS. Never infer the allowed origin from a client-controlled header."""
    headers = handler.headers
    origins = headers.get_all("Origin", [])
    return (headers.get_all("Host", []) == [site]
            and headers.get_all("X-Forwarded-Proto", []) == ["https"]
            and (origins == ["https://" + site] or (not origins and handler.command == "GET"))
            and (headers.get("Sec-Fetch-Site") in (None, "none", "same-origin")
                 or (handler.command == "GET" and handler.path.split("?", 1)[0] in ("/", "/index.html", "/start.html")
                     and headers.get("Sec-Fetch-Mode") == "navigate"
                     and headers.get("Sec-Fetch-Dest") == "document")))
