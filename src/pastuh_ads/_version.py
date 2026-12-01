"""Версия пакета. Единый источник истины — package metadata (pyproject.toml).

При установленном пакете версия читается из importlib.metadata — рассинхрон
с pyproject невозможен по построению. Hardcoded fallback только для
dev-checkout без установки; regression test проверяет его консистентность
с pyproject (incident 1.3.4: строка осталась 1.3.3 при релизе 1.3.4).
"""

try:
    from importlib.metadata import PackageNotFoundError, version as _pkg_version

    try:
        __version__ = _pkg_version("pastuh-ads")
    except PackageNotFoundError:
        __version__ = "1.3.7rc1"  # fallback для неустановленного dev-checkout — синхронизируется тестом
except ImportError:  # Python < 3.8 — не поддерживается, но не роняем import
    __version__ = "1.3.7rc1"
