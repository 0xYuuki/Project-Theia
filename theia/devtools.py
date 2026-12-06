import base64
import binascii
import hashlib
import re
import secrets
import socket
import string
import uuid
from urllib.parse import quote, unquote_plus

from theia.errors import AssistantError


_PW_ALPHABET = string.ascii_letters + string.digits + "!@#$%^&*-_=+"


def generate_uuid_text():
    return str(uuid.uuid4())


def generate_password_text(length=16):
    length = max(8, min(64, int(length)))
    # Ensure at least one uppercase, lowercase, digit, and symbol.
    chars = [
        secrets.choice(string.ascii_uppercase),
        secrets.choice(string.ascii_lowercase),
        secrets.choice(string.digits),
        secrets.choice("!@#$%^&*-_=+"),
    ]
    chars.extend(secrets.choice(_PW_ALPHABET) for _ in range(length - 4))
    secrets.SystemRandom().shuffle(chars)
    return "".join(chars)


def hash_text(algorithm, text):
    data = (text or "").encode("utf-8")
    algo = algorithm.casefold()
    if algo == "sha256":
        return hashlib.sha256(data).hexdigest()
    if algo == "md5":
        return hashlib.md5(data).hexdigest()
    raise AssistantError("Supported hash algorithms are SHA256 and MD5.")


def base64_encode_text(text):
    return base64.b64encode((text or "").encode("utf-8")).decode("ascii")


def base64_decode_text(text):
    clean = "".join((text or "").split())
    if not clean:
        raise AssistantError("Provide Base64 text to decode.")
    try:
        raw = base64.b64decode(clean, validate=True)
    except (binascii.Error, ValueError) as error:
        raise AssistantError("That is not valid Base64 data.") from error
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as error:
        raise AssistantError("Decoded Base64 bytes are not valid UTF-8 text.") from error


def check_local_port(port):
    port = int(port)
    if not (1 <= port <= 65535):
        return "Port must be between 1 and 65535."
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(0.5)
            code = sock.connect_ex(("127.0.0.1", port))
    except OSError:
        return f"Could not check localhost port {port}."
    if code == 0:
        return f"Localhost port {port} is open (listening)."
    return f"Localhost port {port} is closed."


def devtools_reply(command):
    """Handle pure stateless developer commands (returns reply string or None)."""
    clean = " ".join(command.split()).strip()
    if m := re.fullmatch(r"base64 encode[: ]+(.+)", clean, re.IGNORECASE):
        if m[1].strip().casefold() == "clipboard":
            return None
        return f"Base64: {base64_encode_text(m[1])}"
    if m := re.fullmatch(r"base64 decode[: ]+(.+)", clean, re.IGNORECASE):
        if m[1].strip().casefold() == "clipboard":
            return None
        return f"Decoded: {base64_decode_text(m[1])}"
    if m := re.fullmatch(r"url encode[: ]+(.+)", clean, re.IGNORECASE):
        return f"URL encoded: {quote(m[1], safe='')}"
    if m := re.fullmatch(r"url decode[: ]+(.+)", clean, re.IGNORECASE):
        return f"URL decoded: {unquote_plus(m[1])}"
    if m := re.fullmatch(r"(sha256|md5)(?:\s+hash)?[: ]+(.+)", clean, re.IGNORECASE):
        if m[2].strip().casefold() == "clipboard":
            return None
        digest = hash_text(m[1], m[2])
        return f"{m[1].upper()}: {digest}"
    if m := re.fullmatch(r"(?:check |is )?(?:local(?:host)? )?port (\d{1,5})(?: open| listening)?", clean, re.IGNORECASE):
        return check_local_port(int(m[1]))
    return None
