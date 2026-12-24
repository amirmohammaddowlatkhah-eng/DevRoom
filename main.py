"""
DevRoom - AI-Native Python IDE
Entry point for the application.
"""
import sys
import os

# ── 1. Ensure project root is on sys.path
PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

# ── 2. Now imports work correctly
from app.bootstrap import bootstrap


def main() -> int:
    """Application entry point. Returns exit code."""
    try:
        return bootstrap()
    except Exception as exc:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        print(f"\n[DevRoom] Fatal error during startup: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
    
    