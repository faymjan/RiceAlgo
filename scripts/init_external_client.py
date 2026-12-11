#!/usr/bin/env python
"""Initialize or update an external client record and issue an API key.

Creates a row in alg.external_clients and issues a new API key in
alg.external_api_keys.  Only the key prefix + SHA-256 hash are stored in the
database; the full key is printed once and never saved.

Idempotent: running again with the same --client-name updates allowed_algorithms
and optionally issues a fresh key if --rotate-key is passed.

Usage
-----
    # Create client with access to all five algorithms:
    RICE_ALGORITHMS_DATABASE_URL="postgresql+asyncpg://..." \\
        python scripts/init_external_client.py \\
        --client-name "外部部门测试系统" \\
        --allowed-algorithms all

    # Restrict to specific algorithms:
    RICE_ALGORITHMS_DATABASE_URL="postgresql+asyncpg://..." \\
        python scripts/init_external_client.py \\
        --client-name "施肥处方部门" \\
        --allowed-algorithms rgb_fertilizer_prescription,satellite_fertilizer_prescription \\
        --contact-name "张三" \\
        --contact-phone "138xxxxxxxx"

    # Rotate API key for an existing client:
    RICE_ALGORITHMS_DATABASE_URL="postgresql+asyncpg://..." \\
        python scripts/init_external_client.py \\
        --client-name "外部部门测试系统" \\
        --rotate-key

Exit: 0 = success, 1 = error.
Requires: sqlalchemy>=2.0, asyncpg>=0.29
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import re
import secrets
import sys
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

_ALL_ALGORITHM_KEYS = [
    "rice_cultivation_plan",
    "rgb_fertilizer_prescription",
    "uav_multispectral_fertilizer_prescription",
    "satellite_fertilizer_prescription",
    "rice_phenology_prediction",
]

_KEY_PREFIX = "ricekey_"
_KEY_RANDOM_LENGTH = 32   # hex chars after the prefix
_KEY_STORED_PREFIX_LEN = 16  # prefix + first 8 random hex chars stored in DB


# ---------------------------------------------------------------------------
# Key generation + hashing
# ---------------------------------------------------------------------------

def _generate_api_key() -> str:
    """Generate a random API key: ricekey_ + 32 random hex chars."""
    return _KEY_PREFIX + secrets.token_hex(_KEY_RANDOM_LENGTH // 2)


def _key_prefix_for_db(full_key: str) -> str:
    """Return the safe-to-log prefix stored in alg.external_api_keys."""
    return full_key[:_KEY_STORED_PREFIX_LEN]


def _hash_key(full_key: str) -> str:
    """Return sha256:<hexdigest> of the full key for DB storage."""
    digest = hashlib.sha256(full_key.encode("utf-8")).hexdigest()
    return f"sha256:{digest}"


# ---------------------------------------------------------------------------
# Async core
# ---------------------------------------------------------------------------

async def _main_async(args: argparse.Namespace) -> None:
    from sqlalchemy.ext.asyncio import create_async_engine
    from sqlalchemy import text

    db_url = os.environ.get("RICE_ALGORITHMS_DATABASE_URL", "").strip()
    if not db_url:
        print("ERROR: RICE_ALGORITHMS_DATABASE_URL is not set.")
        print()
        print("  Example:")
        print('    RICE_ALGORITHMS_DATABASE_URL="postgresql+asyncpg://rice_alg:PASSWORD@db-host:5432/rice_algorithms_runtime"')
        sys.exit(1)

    display_url = re.sub(r":([^@:/]+)@", ":***@", db_url)
    print(f"\nConnecting to: {display_url}")

    # Resolve allowed_algorithms
    if args.allowed_algorithms.strip().lower() == "all":
        allowed: list[str] = []   # empty = all permitted per schema convention
        allowed_display = "all (empty array = unrestricted)"
    else:
        allowed = [k.strip() for k in args.allowed_algorithms.split(",") if k.strip()]
        unknown = [k for k in allowed if k not in _ALL_ALGORITHM_KEYS]
        if unknown:
            print(f"ERROR: Unknown algorithm_key(s): {unknown}")
            print(f"  Valid keys: {_ALL_ALGORITHM_KEYS}")
            sys.exit(1)
        allowed_display = ", ".join(allowed)

    engine = create_async_engine(db_url, echo=False)

    try:
        async with engine.begin() as conn:
            # -----------------------------------------------------------------
            # 1. Upsert alg.external_clients
            # -----------------------------------------------------------------
            existing = await conn.execute(
                text("""
                    SELECT client_id, status, allowed_algorithms
                    FROM alg.external_clients
                    WHERE client_name = :name
                """),
                {"name": args.client_name},
            )
            row = existing.fetchone()

            if row is None:
                # New client
                result = await conn.execute(
                    text("""
                        INSERT INTO alg.external_clients
                            (client_name, contact_name, contact_phone,
                             allowed_algorithms, status, notes)
                        VALUES
                            (:name, :contact_name, :contact_phone,
                             CAST(:allowed_algorithms AS jsonb), 'active', :notes)
                        RETURNING client_id
                    """),
                    {
                        "name": args.client_name,
                        "contact_name": args.contact_name or None,
                        "contact_phone": args.contact_phone or None,
                        "allowed_algorithms": json.dumps(allowed),
                        "notes": args.notes or None,
                    },
                )
                client_id = str(result.fetchone()[0])
                client_action = "created"
                print(f"\n  NEW client created")
            else:
                client_id = str(row[0])
                client_action = "updated"
                # Update allowed_algorithms (and contact info if provided)
                update_fields = ["allowed_algorithms = CAST(:allowed_algorithms AS jsonb)",
                                 "updated_at = NOW()"]
                params: dict = {
                    "client_id": client_id,
                    "allowed_algorithms": json.dumps(allowed),
                }
                if args.contact_name:
                    update_fields.append("contact_name = :contact_name")
                    params["contact_name"] = args.contact_name
                if args.contact_phone:
                    update_fields.append("contact_phone = :contact_phone")
                    params["contact_phone"] = args.contact_phone
                if args.notes:
                    update_fields.append("notes = :notes")
                    params["notes"] = args.notes

                await conn.execute(
                    text(f"""
                        UPDATE alg.external_clients
                        SET {", ".join(update_fields)}
                        WHERE client_id = :client_id
                    """),
                    params,
                )
                print(f"\n  EXISTING client found — updated")

            # -----------------------------------------------------------------
            # 2. Issue API key (always on create; on update only if --rotate-key)
            # -----------------------------------------------------------------
            issue_key = (client_action == "created") or args.rotate_key

            full_key: str | None = None
            key_id: str | None = None

            if issue_key:
                full_key = _generate_api_key()
                key_prefix = _key_prefix_for_db(full_key)
                key_hash = _hash_key(full_key)

                # Revoke previous active keys for this client if rotating
                if args.rotate_key:
                    revoked = await conn.execute(
                        text("""
                            UPDATE alg.external_api_keys
                            SET status = 'revoked', updated_at = NOW()
                            WHERE client_id = :client_id AND status = 'active'
                            RETURNING api_key_id
                        """),
                        {"client_id": client_id},
                    )
                    n_revoked = len(revoked.fetchall())
                    if n_revoked:
                        print(f"  Revoked {n_revoked} previous active key(s)")

                key_result = await conn.execute(
                    text("""
                        INSERT INTO alg.external_api_keys
                            (client_id, api_key_prefix, api_key_hash, description, status)
                        VALUES
                            (:client_id, :prefix, :hash, :description, 'active')
                        RETURNING api_key_id
                    """),
                    {
                        "client_id": client_id,
                        "prefix": key_prefix,
                        "hash": key_hash,
                        "description": args.key_description or f"Issued for {args.client_name}",
                    },
                )
                key_id = str(key_result.fetchone()[0])
            else:
                # Show existing active key prefix
                existing_key = await conn.execute(
                    text("""
                        SELECT api_key_id, api_key_prefix
                        FROM alg.external_api_keys
                        WHERE client_id = :client_id AND status = 'active'
                        ORDER BY created_at DESC
                        LIMIT 1
                    """),
                    {"client_id": client_id},
                )
                kr = existing_key.fetchone()
                if kr:
                    key_id = str(kr[0])
                    print(f"  Active key prefix: {kr[1]}...")
                    print("  (Key not reissued — pass --rotate-key to generate a new key)")

    finally:
        await engine.dispose()

    # -----------------------------------------------------------------
    # 3. Print summary
    # -----------------------------------------------------------------
    print()
    print("=" * 64)
    print("  EXTERNAL CLIENT SUMMARY")
    print("=" * 64)
    print(f"  client_name      : {args.client_name}")
    print(f"  client_id        : {client_id}")
    print(f"  status           : active")
    print(f"  allowed_algorithms: {allowed_display}")
    if args.contact_name:
        print(f"  contact_name     : {args.contact_name}")
    if args.contact_phone:
        print(f"  contact_phone    : {args.contact_phone}")
    if key_id:
        print(f"  api_key_id       : {key_id}")

    if full_key:
        print()
        print("  ┌─────────────────────────────────────────────────────────┐")
        print("  │  API KEY — SHOWN ONCE, COPY NOW, WILL NOT BE SHOWN AGAIN │")
        print("  ├─────────────────────────────────────────────────────────┤")
        print(f"  │  {full_key:<57}│")
        print("  └─────────────────────────────────────────────────────────┘")
        print()
        print("  Set this as RICE_EXTERNAL_API_KEY on algorithm_hub:")
        print(f"    export RICE_EXTERNAL_API_KEY={full_key}")
        print()
        print("  Share with the external department as X-API-Key header:")
        print(f"    X-API-Key: {full_key}")
    else:
        print()
        print("  No new key issued.  Pass --rotate-key to generate a new key.")

    print()


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Initialize or update an external client and issue an API key",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    p.add_argument(
        "--client-name", required=True,
        help='Client display name, e.g. "外部部门测试系统"',
    )
    p.add_argument(
        "--allowed-algorithms", default="all",
        help=(
            '"all" (default) or comma-separated algorithm_key list, e.g. '
            '"rice_cultivation_plan,rgb_fertilizer_prescription"'
        ),
    )
    p.add_argument("--contact-name", default="", help="Contact person name")
    p.add_argument("--contact-phone", default="", help="Contact phone number")
    p.add_argument("--notes", default="", help="Optional notes for this client")
    p.add_argument(
        "--key-description", default="",
        help="Description stored with the API key record",
    )
    p.add_argument(
        "--rotate-key", action="store_true",
        help="Revoke existing active keys and issue a fresh key",
    )
    return p.parse_args()


def main() -> None:
    args = parse_args()
    asyncio.run(_main_async(args))


if __name__ == "__main__":
    main()
