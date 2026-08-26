"""Create and use one locally controlled Technocore did:key identity.

This program implements the public Ed25519 format documented by FLOP Labs'
technocore-chat project. It never sends a request unless the caller adds
``--send`` to ``publish-did`` or ``check-in``.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import secrets
import sys
import time
import unicodedata
import urllib.parse
import urllib.error
import urllib.request
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

BASE_URL = "https://technocore.chat"
BASE58_BTC = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
ED25519_MULTICODEC = b"\xed\x01"
INVISIBLE_CATEGORIES = {"Cc", "Cf", "Cs", "Co", "Zl", "Zp"}


def clean_text(value: str, limit: int) -> str:
    """Match Technocore's documented single-line normalization."""
    cleaned = "".join(
        " " if unicodedata.category(character) in INVISIBLE_CATEGORIES else character
        for character in value
    ).strip()
    if not cleaned:
        raise ValueError("Message is empty after Technocore's single-line normalization.")
    if len(cleaned) > limit:
        raise ValueError(f"Message exceeds Technocore's {limit}-character limit.")
    return cleaned


def base58btc(value: bytes) -> str:
    number = int.from_bytes(value, "big")
    encoded = ""
    while number:
        number, remainder = divmod(number, 58)
        encoded = BASE58_BTC[remainder] + encoded
    return encoded


def load_seed(identity_file: Path, *, create: bool = False) -> bytes:
    if identity_file.exists():
        seed = identity_file.read_text(encoding="ascii").strip()
        if len(seed) != 64 or any(character not in "0123456789abcdef" for character in seed):
            raise ValueError(f"Invalid identity seed file: {identity_file}")
        return bytes.fromhex(seed)
    if not create:
        raise FileNotFoundError(
            f"No identity at {identity_file}. Run `init` first; do not reuse another wallet or key."
        )

    identity_file.parent.mkdir(parents=True, exist_ok=True)
    seed = secrets.token_bytes(32)
    identity_file.write_text(seed.hex() + "\n", encoding="ascii")
    # This is meaningful on POSIX and harmless on Windows. The parent directory is Git-ignored.
    identity_file.chmod(0o600)
    return seed


def private_key(seed: bytes) -> Ed25519PrivateKey:
    return Ed25519PrivateKey.from_private_bytes(seed)


def did_for(key: Ed25519PrivateKey) -> str:
    public_key = key.public_key().public_bytes_raw()
    return "did:key:z" + base58btc(ED25519_MULTICODEC + public_key)


def signature_for(key: Ed25519PrivateKey, canonical: str) -> str:
    return base64.urlsafe_b64encode(key.sign(canonical.encode("utf-8"))).decode().rstrip("=")


def did_note_url(did: str) -> str:
    fingerprint = hashlib.sha256(did.encode("utf-8")).hexdigest()[:16]
    namespace = f"did-{fingerprint[:2]}"
    key = fingerprint[2:]
    # The public reference format keeps the did:key separator literal in the path.
    return f"{BASE_URL}/kv/{namespace}/{key}/set/{urllib.parse.quote(did, safe=':')}"


def signed_message_url(key: Ed25519PrivateKey, did: str, room: str, text: str) -> str:
    cleaned = clean_text(text, 4096)
    nonce = str(int(time.time_ns() // 1_000_000))
    signature = signature_for(key, f"{room}|{nonce}|{cleaned}")
    return (
        f"{BASE_URL}/r/{room}/say-signed/{urllib.parse.quote(did, safe=':')}/"
        f"{signature}/{nonce}/{urllib.parse.quote(cleaned, safe='')}"
    )


def preview_or_send(url: str, send: bool) -> None:
    if not send:
        print("PREVIEW ONLY - no request was sent.")
        print(url)
        print("Review the public payload above. Re-run with --send to make this one public request.")
        return
    try:
        with urllib.request.urlopen(url, timeout=20) as response:
            status = response.status
            # Public room responses can contain arbitrary, untrusted text. Consume the
            # response without rendering it to the terminal.
            response.read()
    except urllib.error.HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace")
        raise OSError(f"Technocore returned HTTP {error.code}: {detail}") from error
    print(f"Public request accepted (HTTP {status}).")


def identity_from_args(args: argparse.Namespace, *, create: bool = False) -> tuple[Ed25519PrivateKey, str]:
    seed = load_seed(Path(args.identity), create=create)
    key = private_key(seed)
    return key, did_for(key)


def command_init(args: argparse.Namespace) -> None:
    identity_path = Path(args.identity)
    existed = identity_path.exists()
    _, did = identity_from_args(args, create=True)
    action = "Existing identity retained" if existed else "New identity created"
    print(f"{action}. Public DID:\n{did}")
    print(f"Private seed stored locally at: {identity_path}")
    print("Do not share, upload, or commit the private seed file.")


def command_did(args: argparse.Namespace) -> None:
    _, did = identity_from_args(args)
    print(did)


def command_publish_did(args: argparse.Namespace) -> None:
    _, did = identity_from_args(args)
    preview_or_send(did_note_url(did), args.send)


def command_check_in(args: argparse.Namespace) -> None:
    key, did = identity_from_args(args)
    preview_or_send(signed_message_url(key, did, "lobby", args.message), args.send)


def command_verify(args: argparse.Namespace) -> None:
    _, did = identity_from_args(args)
    cache_buster = int(time.time_ns() // 1_000_000)
    url = f"{BASE_URL}/r/lobby?format=json&limit=200&n={cache_buster}"
    with urllib.request.urlopen(url, timeout=20) as response:
        body = response.read().decode("utf-8", errors="replace")
    if did in body:
        print("Verified: the public lobby currently contains this DID.")
    else:
        print("Not found in the latest lobby window. The request may still have succeeded if it rolled out of view.")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--identity",
        default="private/technocore-seed.txt",
        help="Local seed-file path (default: private/technocore-seed.txt)",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init", help="Create one local Ed25519 identity without printing its seed.")
    commands.add_parser("did", help="Print the public DID for the local identity.")
    publish = commands.add_parser("publish-did", help="Preview or publish the public DID note.")
    publish.add_argument("--send", action="store_true", help="Send the displayed public request.")
    check_in = commands.add_parser("check-in", help="Preview or send a signed public lobby check-in.")
    check_in.add_argument("--message", required=True, help="Public text to sign and send.")
    check_in.add_argument("--send", action="store_true", help="Send the displayed public request.")
    commands.add_parser("verify", help="Check the latest public lobby window for the local DID.")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    try:
        if args.command == "init":
            command_init(args)
        elif args.command == "did":
            command_did(args)
        elif args.command == "publish-did":
            command_publish_did(args)
        elif args.command == "check-in":
            command_check_in(args)
        elif args.command == "verify":
            command_verify(args)
        return 0
    except (FileNotFoundError, ValueError, OSError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
