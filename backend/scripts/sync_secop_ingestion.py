#!/usr/bin/env python3
"""Manual SECOP ingestion catch-up (new tenders + state refresh)."""
from __future__ import annotations

import argparse
import sys

from app.services.tender_ingestion import fetch_and_store_new_tenders


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Run SECOP ingestion manually (same job as the scheduler)."
    )
    parser.parse_args()
    fetch_and_store_new_tenders()
    return 0


if __name__ == "__main__":
    sys.exit(main())
