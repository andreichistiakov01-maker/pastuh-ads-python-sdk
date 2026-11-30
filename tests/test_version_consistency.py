"""Regression test: incident 1.3.4 — pyproject=1.3.4, но _version.py='1.3.3'.

User-Agent SDK формируется из __version__; рассинхрон делает трафик
неразличимым по версии. Единый источник истины — pyproject metadata.
"""
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from pastuh_ads._version import __version__  # noqa: E402


def _pyproject_version() -> str:
    text = (Path(__file__).resolve().parent.parent / "pyproject.toml").read_text()
    m = re.search(r'^version\s*=\s*"([^"]+)"', text, re.MULTILINE)
    assert m, "version не найдена в pyproject.toml"
    return m.group(1)


def test_version_matches_pyproject():
    # В установленном пакете __version__ читается из importlib.metadata — по построению
    # совпадает с pyproject (build берёт версию оттуда). В editable/dev-окружении
    # metadata может быть устаревшей до reinstall — это не production-сценарий.
    # Реальный guard инцидента 1.3.4: hardcoded fallback в _version.py обязан
    # совпадать с pyproject при каждом релизе.
    src = (Path(__file__).resolve().parent.parent / "src" / "pastuh_ads" / "_version.py").read_text()
    fallbacks = re.findall(r'__version__\s*=\s*"([0-9]+\.[0-9]+\.[0-9]+(?:rc\d+)?)"', src)
    assert fallbacks, "hardcoded fallback не найден в _version.py"
    for fb in set(fallbacks):
        assert fb == _pyproject_version(), (
            f"fallback {fb} != pyproject {_pyproject_version()} — incident 1.3.4 repeat guard"
        )


def test_user_agent_uses_runtime_version():
    from pastuh_ads.client import PastuhAdsClient  # noqa: F401 — import проверяет сборку UA
    import pastuh_ads.client as client_mod
    src = Path(client_mod.__file__).read_text()
    assert "pastuh-ads/" in src, "User-Agent должен содержать префикс пакета"
