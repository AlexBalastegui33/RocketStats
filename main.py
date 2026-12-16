"""Convenience launcher so PyCharm users can run either `main.py` or `src/main.py`."""

from src.main import main

if __name__ == "__main__":
    raise SystemExit(main())
