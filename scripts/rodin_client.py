"""Opt-in Rodin image-to-GLB source generation for AutoTA. See rodin-adapter.md."""

import argparse
import hashlib
import http.client
import json
import math
import secrets
import struct
import sys
import time
import uuid
from contextlib import closing
from pathlib import Path
from urllib.parse import unquote, urlsplit

TRIAL = "vibecoding"
SETTINGS = dict(tier="Gen-2.5-Low", geometry_file_format="glb",
                material="PBR", mesh_mode="Raw", quality="low")
ESTIMATE = 0.5  # Credits for this preset. Verify current pricing before approval.
MAX_IMAGE = 16 * 1024 * 1024
MAX_GLB = 256 * 1024 * 1024


class Stop(Exception):
    """Only local, safe messages may reach the console."""


def credential(path):
    value = path.read_text(encoding="utf-8-sig").strip() if path else ""
    if value and not all(33 <= ord(c) <= 126 for c in value):
        raise Stop("Expected one API token in the specified file.")
    return value or TRIAL


def image_type(image):
    if image.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if image.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    raise Stop("Expected a PNG or JPEG.")


def multipart(image):
    kind = image_type(image)
    boundary = secrets.token_hex(24)
    fields = "".join(
        f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'
        for name, value in SETTINGS.items()
    )
    header = (fields + f'--{boundary}\r\nContent-Disposition: form-data; name="images"; '
              f'filename="source.{kind}"\r\nContent-Type: image/{kind}\r\n\r\n')
    return header.encode() + image + f"\r\n--{boundary}--\r\n".encode(), (
        f"multipart/form-data; boundary={boundary}"
    )


class PollLater(Exception):
    pass


def api(key, endpoint, payload=None, *, timeout=60):
    headers = {"Authorization": "Bearer " + key}
    body = None
    if endpoint == "rodin":
        body, headers["Content-Type"] = payload
    elif payload is not None:
        body = json.dumps(payload).encode()
        headers["Content-Type"] = "application/json"
    # A single request on a fixed origin. http.client never follows redirects.
    with closing(http.client.HTTPSConnection("api.hyper3d.com", timeout=timeout)) as conn:
        conn.request("GET" if body is None else "POST", "/api/v2/" + endpoint, body, headers)
        with conn.getresponse() as response:
            if response.status == 429 and endpoint == "status":
                seconds = response.getheader("Retry-After", "")
                if seconds.isascii() and seconds.isdecimal():
                    raise PollLater(int(seconds))
            if response.status != (200 if body is None else 201):
                raise Stop(f"{endpoint} HTTP {response.status}. Check the task before retrying.")
            data = response.read(1024 * 1024 + 1)
    if len(data) > 1024 * 1024:
        raise Stop("Oversized API response.")
    result = json.loads(data)
    if not isinstance(result, dict) or "error" in result:
        raise Stop(f"Rodin rejected {endpoint}. Check the input, access and credits.")
    return result


def credits(value):
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        raise Stop("Invalid credit amount.")
    return value


def balance(key):
    return credits(api(key, "check_balance").get("balance"))


def identifier(value):
    if not isinstance(value, str) or str(uuid.UUID(value)) != value.lower():
        raise Stop("Invalid Rodin identifier.")
    return value.lower()


def wait_for_jobs(key, jobs):
    token = jobs["subscription_key"]
    ids = jobs["uuids"]
    if not isinstance(token, str) or not token.strip() or not isinstance(ids, list) or not ids:
        raise Stop("Incomplete job subscription.")
    expected = {identifier(item) for item in ids}
    if len(expected) != len(ids):
        raise Stop("Duplicate job identifier.")
    deadline = time.monotonic() + 1200
    delay = 5
    while time.monotonic() + delay < deadline:
        time.sleep(delay)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        try:
            rows = api(key, "status", {"subscription_key": token},
                       timeout=min(60, remaining))["jobs"]
        except PollLater as exc:
            delay = max(delay, exc.args[0])
            continue
        if not isinstance(rows, list) or not rows:
            raise Stop("Empty job status.")
        states = {row["status"] for row in rows}
        if "Failed" in states:
            raise Stop("Rodin job failed.")
        if not states <= {"Done", "Waiting", "Generating"}:
            raise Stop("Unknown job status.")
        seen = {identifier(row["uuid"]) for row in rows}
        if not seen <= expected or len(rows) != len(seen):
            raise Stop("Unexpected job identifiers.")
        if seen == expected and states == {"Done"}:
            return
        delay = min(delay * 2, 30)
    raise Stop("Polling timed out. The remote task may still run.")


def download(files, folder):
    matches = [f["url"] for f in files if f["name"].lower().endswith(".glb")]
    if len(matches) != 1:
        raise Stop("Expected exactly one GLB.")
    url = urlsplit(matches[0])
    if (url.scheme != "https" or not url.hostname or url.username is not None
            or url.port not in (None, 443) or url.fragment):
        raise Stop("Invalid artifact URL.")
    # Signed GET only. Never reuse an authenticated API connection or server filename.
    part = folder / "source.glb.part"
    digest = hashlib.sha256()
    with closing(http.client.HTTPSConnection(url.hostname, timeout=90)) as conn:
        conn.request("GET", url.path + ("?" + url.query if url.query else ""))
        with conn.getresponse() as response:
            if response.status != 200:
                raise Stop(f"Artifact HTTP {response.status}.")
            header = response.read(12)
            if len(header) != 12 or header[:8] != b"glTF\x02\x00\x00\x00":
                raise Stop("Invalid GLB header.")
            size = struct.unpack_from("<I", header, 8)[0]
            if not 24 <= size <= MAX_GLB:
                raise Stop("Invalid or oversized GLB.")
            with part.open("xb") as out:
                chunk = header
                while chunk:
                    if out.tell() + len(chunk) > size:
                        raise Stop("GLB exceeds its declared size.")
                    out.write(chunk)
                    digest.update(chunk)
                    chunk = response.read(65536)
                if out.tell() != size:
                    raise Stop("Truncated GLB.")
    part.rename(folder / "source.glb")
    return {"file": "source.glb", "bytes": size, "sha256": digest.hexdigest()}


def record(path, data):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(data, stream, indent=2)
        stream.write("\n")


def generate(args, key, mode):
    if args.confirm_upload != mode or not args.acknowledge_billable:
        raise Stop("Confirm upload in the selected mode and acknowledge the approved budget.")
    if credits(args.max_credits) < ESTIMATE:
        raise Stop("Budget below the preset estimate.")
    folder = args.output
    if not folder.is_absolute() or not folder.parent.is_dir() or folder.exists():
        raise Stop("Specify a fresh absolute stage under an existing output root.")
    if not args.image.is_file():
        raise Stop("Missing input file.")
    with args.image.open("rb") as stream:
        image = stream.read(MAX_IMAGE + 1)
    if len(image) > MAX_IMAGE:
        raise Stop("Provide a PNG or JPEG up to 16 MiB.")
    if key.encode() in image:
        raise Stop("Refusing to send credentials in image data.")
    payload = multipart(image)
    before = balance(key)
    if before < ESTIMATE:
        raise Stop("Insufficient balance for the estimate.")
    folder.mkdir(mode=0o700)
    attempt = dict(provider="rodin", mode=mode, settings=SETTINGS,
                   image_sha256=hashlib.sha256(image).hexdigest(),
                   approved_credits=args.max_credits, balance_before=before)
    record(folder / "submission-attempt.json", attempt)
    result = api(key, "rodin", payload)
    task = identifier(result["uuid"])
    record(folder / "task.json", {"task_id": task})
    submission = {"task_id": task}
    if "consumed" in result:
        submission["consumed"] = credits(result["consumed"])
        if submission["consumed"] > args.max_credits:
            print("Reported reservation exceeds approval. Review the account.", file=sys.stderr)
    wait_for_jobs(key, result["jobs"])
    files = api(key, "download", {"task_uuid": task})["list"]
    if any(key in unquote(f.get("url", "")) for f in files):
        raise Stop("Credential in artifact URL.")
    artifact = download(files, folder)
    receipt = dict(attempt, **submission, endpoint_or_action="rodin",
                   task_status_snapshot="Done", downloaded=[artifact],
                   generated_utc=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                   validation_status="prototype",
                   validation_note="Source only. Run the AutoTA audit and engine gates.")
    try:
        receipt["balance_after"] = balance(key)
    except (Stop, OSError, http.client.HTTPException, ValueError, OverflowError):
        receipt["balance_after"] = None
        print("Post-run balance unavailable.", file=sys.stderr)
    record(folder / "generation-receipt.json", receipt)
    print("Saved source.glb and generation-receipt.json (prototype).")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--key-file", type=Path, help="One token. Omit for public evaluation.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("balance")
    run = commands.add_parser("generate", allow_abbrev=False)
    run.add_argument("--image", type=Path, required=True)
    run.add_argument("--output", type=Path, required=True)
    run.add_argument("--confirm-upload", choices=["trial", "personal"], required=True)
    run.add_argument("--acknowledge-billable", action="store_true")
    run.add_argument("--max-credits", type=float, required=True)
    args = parser.parse_args(argv)
    mode = None
    try:
        key = credential(args.key_file)
        mode = "trial" if key == TRIAL else "personal"
        notice = "public trial (limited)" if mode == "trial" else "personal key (may spend credits)"
        print(f"Rodin {notice}. One Gen-2.5-Low task estimated at {ESTIMATE} credits.",
              file=sys.stderr, flush=True)
        if args.command == "balance":
            print(json.dumps({"balance": balance(key)}))
        else:
            generate(args, key, mode)
        return 0
    except Stop as exc:
        print(exc, file=sys.stderr)
    except (OSError, http.client.HTTPException, ValueError, TypeError, KeyError,
            AttributeError, OverflowError, RecursionError):
        print("File, network or response error. Check the local stage.", file=sys.stderr)
    if args.command == "generate":
        print("Check task history before resubmitting. An accepted job may incur charges.",
              file=sys.stderr)
    if mode == "trial":
        print("You can supply your own --key-file for a separately approved retry.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
