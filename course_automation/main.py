"""
main.py
=======

Thin script entrypoint kept for the original ``python main.py``
workflow.  Adjusts ``sys.path`` so the in-tree subpackages
(``config``, ``core``, ``infrastructure``, ``middleware``,
``humanization``, ``workflows``) resolve, then delegates to
``cli.main``.

If you ``pip install -e .`` (see ``pyproject.toml``) you can also run
the bot via the ``course-automation`` console script and skip this
shim entirely.
"""

from __future__ import annotations

import sys
from pathlib import Path


def _bootstrap_sys_path() -> None:
    """Insert the project directory at the front of ``sys.path``.

    Imports inside the codebase use absolute names (``from config.settings
    import ...``) - that resolves once the project directory is on the
    path, regardless of where you launch the script from.
    """
    here = Path(__file__).resolve().parent
    if str(here) not in sys.path:
        sys.path.insert(0, str(here))


def main() -> int:
    _bootstrap_sys_path()
    from cli import main as cli_main  # noqa: WPS433 - intentional late import

    return cli_main()


if __name__ == "__main__":
    sys.exit(main())
