"""``python -m digital_oracle`` runs the same CLI as the ``digital-oracle`` script."""

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
