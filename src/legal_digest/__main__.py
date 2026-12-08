"""Allow running the pipeline via `python -m legal_digest`."""

from legal_digest.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
