"""Generate one illustration using the configured provider."""

import argparse
import sys
from pathlib import Path

from healthvideo.storage.files import sha256_file
from healthvideo.visuals.illustration import (
    PROVIDER_NAMES,
    read_receipt,
    select_provider,
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prompt", required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--provider", choices=PROVIDER_NAMES, help="Use one provider, without failover.")
    parser.add_argument("--width", type=int, default=1920)
    parser.add_argument("--height", type=int, default=1080)
    parser.add_argument("--seed", type=int, default=0, help="Use a new seed for a fresh generation.")
    args = parser.parse_args()
    try:
        provider = select_provider(name=args.provider)
        result = provider.generate_illustration(
            args.prompt, out=args.out, width=args.width, height=args.height, seed=args.seed,
        )
    except (RuntimeError, ValueError) as error:
        parser.exit(1, f"{error}\n")
    receipt = read_receipt(result, sha256_file(result))
    print(f"{receipt.get('model_id', provider.MODEL_ID)} → {result}")
    return 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    raise SystemExit(main())
