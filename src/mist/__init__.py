"""MisT パッケージのエントリポイントおよびバージョン情報の定義。"""

from __future__ import annotations

from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as _package_version

try:
    # インストール済みパッケージのメタデータ（pyproject.toml 由来）からバージョンを取得する
    __version__ = _package_version("mist")
except PackageNotFoundError:
    # 未インストール環境での開発実行時はフォールバック用の開発バージョンを設定する
    __version__ = "0.0.0-dev"

__all__ = ["__version__"]
