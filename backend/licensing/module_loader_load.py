# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Import helpers for :class:`ModuleLoader`: the runtime copy, the import itself,
the translator injection and the migration-compatibility gate.

Split out of ``backend.licensing.module_loader`` (line-count cap).  The
signature gate stays there (``ModuleLoader.verify_engine_file``), so it is
still the one chokepoint every load passes through.
"""

import importlib.util
import os
import sys
from typing import Any

from sqlalchemy.orm import sessionmaker

from backend.licensing import engine_runtime
from backend.persistence import db as db_module
from backend.utils.verbosity_logger import get_logger

logger = get_logger("backend.licensing.module_loader")


class ModuleLoaderLoadMixin:
    """Runtime copy + import + per-module wiring for ModuleLoader."""

    def _runtime_path(self, module_code: str, file_path: str) -> str:
        """The file to import: ``file_path``'s per-build runtime copy.

        Falls back to ``file_path`` itself (with a warning) when the copy
        cannot be made -- a full disk, say.  The engine then still loads and
        runs; only a later live swap of it would not take effect until a
        restart, and ``engine_restart`` reports that.
        """
        try:
            return engine_runtime.prepare_copy(module_code, file_path)
        except (OSError, ValueError) as exc:
            logger.warning(
                "Could not make a runtime copy of %s (%s); loading it in place, "
                "so a later update of it needs a restart",
                module_code,
                exc,
            )
            return file_path

    @staticmethod
    def _exec_engine(module_code: str, file_path: str) -> Any:
        """Import ``file_path`` as module ``module_code`` and return it.

        A file at a path this process has not loaded before maps a new copy
        of the library, so this is also how a live swap loads a new build.
        ``sys.modules`` points at the new module only once it imported; on
        failure the previous entry is put back.
        """
        spec = importlib.util.spec_from_file_location(module_code, file_path)
        if spec is None or spec.loader is None:
            raise ImportError(f"cannot build a module spec for {file_path}")
        module = importlib.util.module_from_spec(spec)
        previous = sys.modules.get(module_code)
        sys.modules[module_code] = module
        try:
            spec.loader.exec_module(module)
        except BaseException:
            if previous is None:
                sys.modules.pop(module_code, None)
            else:
                sys.modules[module_code] = previous
            raise
        return module

    def _inject_module_translator(
        self, module_code: str, module: Any, file_path: str
    ) -> None:
        """Bind a Pro+ module's ``_`` to its own bundled gettext catalog.

        The plugin bundle places ``locales/`` next to the ``.so``; we point a
        per-module, request-language-aware translator at it.  No-op (and never
        raises) for modules without translatable strings (no ``set_translator``)
        or without a bundled catalog (the translator falls back to English)."""
        set_translator = getattr(module, "set_translator", None)
        if not callable(set_translator):
            return
        try:
            from backend.i18n import module_translation  # noqa: PLC0415

            locales_dir = os.path.join(os.path.dirname(file_path), "locales")
            set_translator(module_translation(module_code, locales_dir))
            logger.debug(
                "Bound i18n catalog for module %s (locales=%s)",
                module_code,
                locales_dir,
            )
        except Exception as exc:  # never let i18n wiring break module load
            logger.warning(
                "Could not bind i18n catalog for module %s: %s", module_code, exc
            )

    def _check_migration_compatibility(self, module_code: str, module: Any) -> bool:
        """Return True if module is compatible with current OSS schema, False otherwise.

        On incompatibility, records the entry in the migration_compat registry
        so the UI can show a banner.  On any internal error we fail-open
        (return True) to avoid breaking deployments that don't have an
        alembic config available -- the schema mismatch will surface as a
        runtime error instead.
        """
        try:
            get_module_info = getattr(module, "get_module_info", None)
            if not callable(get_module_info):
                return True
            module_info = get_module_info()
            if not isinstance(module_info, dict):
                return True
            if "min_oss_alembic_revision" not in module_info:
                return True

            # pylint: disable=import-outside-toplevel
            from backend.licensing.migration_compat import check_module_compatibility

            session_local = sessionmaker(
                autocommit=False, autoflush=False, bind=db_module.get_engine()
            )
            with session_local() as session:
                incompat = check_module_compatibility(
                    module_code=module_code,
                    module_info=module_info,
                    session=session,
                    alembic_cfg_path=self._get_alembic_cfg_path(),
                )
                return incompat is None
        except Exception as exc:  # pylint: disable=broad-exception-caught
            logger.warning(
                "Migration compatibility check failed for %s; assuming compatible: %s",
                module_code,
                exc,
            )
            return True
