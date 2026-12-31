"""Локальные настройки приложения на ``QSettings``.

Здесь хранится только состояние интерфейса и предпочтения пользователя: список
недавних репозиториев, размер и положение главного окна, состояние сплиттеров,
положение графа каждого репозитория (масштаб и центр видимой области) и лимит
первоначальной загрузки коммитов.

Никаких учётных данных здесь нет и быть не должно: пути к локальным каталогам,
числа и состояние Qt-виджетов. Пароли, токены, URL с логином/паролем и приватные
ключи в настройки не попадают (см. ``SETTINGS_KEYS`` и группу ``graph_views``).

Все значения имеют значения по умолчанию; повреждённые значения читаются как
значения по умолчанию, а не приводят к падению.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
from collections.abc import Iterable, Sequence

from PySide6.QtCore import QByteArray, QSettings
from git_visualizer.presentation.accent import DEFAULT_ACCENT, normalize_accent
from git_visualizer.localization import DEFAULT_LANGUAGE, normalize_language

from git_visualizer.application.services.history_service import DEFAULT_HISTORY_LIMIT
from git_visualizer.domain.models.favorite_repository import (
    FavoriteRepository, FavoriteMutation, MAX_FAVORITE_REPOSITORIES,
)
from git_visualizer.domain.models.repository_location import RepositoryLocation
from git_visualizer.presentation.widgets.graph_view import (
    MAX_ZOOM,
    MIN_ZOOM,
    GraphViewState,
)

# Сколько недавних репозиториев хранится: список не должен расти бесконечно.
MAX_RECENT_REPOSITORIES = 10

# Разумный диапазон лимита первоначальной загрузки коммитов (ТЗ FR-HIST-07).
MIN_HISTORY_LIMIT = 100
MAX_HISTORY_LIMIT = 20_000
HISTORY_LIMIT_STEP = 100

# Полный перечень постоянных ключей QSettings. Положение графа хранится отдельно,
# группами по репозиториям (см. ``GRAPH_VIEW_GROUP``): тест проверяет, что ничего
# другого приложение не сохраняет и учётных данных там нет.
_KEY_RECENT_REPOSITORIES = "recent/repositories"
_KEY_FAVORITES = "favorites/repositories_v1"
_KEY_WINDOW_GEOMETRY = "window/geometry"
_KEY_MAIN_SPLITTER_STATE = "window/main_splitter_state"
_KEY_BODY_SPLITTER_STATE = "window/body_splitter_state"
_KEY_HISTORY_LIMIT = "history/limit"
_KEY_APPEARANCE_THEME = "appearance/theme"
_KEY_APPEARANCE_ACCENT = "appearance/accent"
_KEY_APPEARANCE_LANGUAGE = "appearance/language"
_KEY_STATUS_MESSAGES = "general/show_status_messages"

SETTINGS_KEYS = (
    _KEY_RECENT_REPOSITORIES,
    _KEY_FAVORITES,
    _KEY_WINDOW_GEOMETRY,
    _KEY_MAIN_SPLITTER_STATE,
    _KEY_BODY_SPLITTER_STATE,
    _KEY_HISTORY_LIMIT,
    _KEY_APPEARANCE_THEME,
    _KEY_APPEARANCE_ACCENT,
    _KEY_APPEARANCE_LANGUAGE,
    _KEY_STATUS_MESSAGES,
)

# Группа с положениями графа: graph_views/<sha1 пути>/path|zoom|center_x|center_y.
GRAPH_VIEW_GROUP = "graph_views"
_KEY_VIEW_PATH = "path"
_KEY_VIEW_ZOOM = "zoom"
_KEY_VIEW_CENTER_X = "center_x"
_KEY_VIEW_CENTER_Y = "center_y"

# Ключи прежней версии: один масштаб/центр на всё приложение. Читаются при
# обновлении и переносятся в настройки самого свежего репозитория.
_LEGACY_KEY_GRAPH_ZOOM = "graph/zoom"
_LEGACY_KEY_GRAPH_CENTER_X = "graph/center_x"
_LEGACY_KEY_GRAPH_CENTER_Y = "graph/center_y"
LEGACY_GRAPH_VIEW_KEYS = (
    _LEGACY_KEY_GRAPH_ZOOM,
    _LEGACY_KEY_GRAPH_CENTER_X,
    _LEGACY_KEY_GRAPH_CENTER_Y,
)


def normalize_path_key(path: str) -> str:
    """Ключ сравнения путей: регистр и разделители зависят от ОС."""
    return os.path.normcase(os.path.normpath(path))


def graph_view_group(path: str) -> str:
    """Группа QSettings с положением графа конкретного репозитория."""
    digest = hashlib.sha1(normalize_path_key(path).encode("utf-8")).hexdigest()
    return f"{GRAPH_VIEW_GROUP}/{digest}"


def _clean_paths(paths: Iterable[str]) -> list[str]:
    return [item.strip() for item in paths if isinstance(item, str) and item.strip()]


def remember_recent_repository(
    paths: Sequence[str],
    path: str,
    *,
    limit: int = MAX_RECENT_REPOSITORIES,
) -> tuple[str, ...]:
    """Возвращает список недавних, где ``path`` — первый, без дублей и длиннее ``limit``.

    Порядок — по последнему использованию: только что открытый репозиторий в
    начале, самый старый отбрасывается.
    """
    target = path.strip()
    cleaned = _clean_paths(paths)
    if not target:
        return tuple(cleaned[:limit])
    key = normalize_path_key(target)
    ordered = [target]
    ordered.extend(item for item in cleaned if normalize_path_key(item) != key)
    return tuple(ordered[:limit])


def forget_recent_repository(
    paths: Sequence[str],
    path: str,
) -> tuple[str, ...]:
    """Возвращает список недавних без ``path`` (сравнение путей — по ОС)."""
    key = normalize_path_key(path.strip())
    return tuple(
        item for item in _clean_paths(paths) if normalize_path_key(item) != key
    )


def _read_paths(value: object) -> tuple[str, ...]:
    """Приводит значение QSettings к кортежу путей, не доверяя его типу."""
    if isinstance(value, str):
        items: Iterable[object] = (value,)
    elif isinstance(value, (list, tuple)):
        items = value
    else:
        return ()
    return tuple(
        item.strip() for item in items if isinstance(item, str) and item.strip()
    )


def _read_byte_array(value: object) -> QByteArray | None:
    if isinstance(value, QByteArray) and not value.isEmpty():
        return value
    return None


def _read_float(value: object) -> float | None:
    """Значение QSettings как конечное число; иначе ``None``."""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _valid_history_limit(value: object) -> int:
    """Значение лимита из настроек: неверный тип — умолчание, выход за диапазон — clamp."""
    if isinstance(value, bool) or not isinstance(value, int):
        return DEFAULT_HISTORY_LIMIT
    return max(MIN_HISTORY_LIMIT, min(MAX_HISTORY_LIMIT, value))


class AppSettings:
    """Типизированный доступ к ``QSettings`` с умолчаниями и валидацией.

    Класс не привязан к главному окну: он принимает готовый ``QSettings``,
    поэтому в тестах используется временный INI-файл, а в приложении — обычное
    хранилище платформы (``QSettings()``).
    """

    def __init__(self, settings: QSettings) -> None:
        self._settings = settings

    @classmethod
    def from_default(cls) -> "AppSettings":
        """Настройки текущего пользователя (организация и приложение заданы в ``main``)."""
        return cls(QSettings())

    # --- недавние репозитории ---

    def theme(self) -> str:
        value = self._settings.value(_KEY_APPEARANCE_THEME, "light")
        return "dark" if value == "dark" else "light"

    def set_theme(self, value: str) -> None:
        self._settings.setValue(_KEY_APPEARANCE_THEME, "dark" if value == "dark" else "light")

    def accent(self) -> str:
        return normalize_accent(self._settings.value(_KEY_APPEARANCE_ACCENT, DEFAULT_ACCENT))

    def set_accent(self, value: str) -> None:
        self._settings.setValue(_KEY_APPEARANCE_ACCENT, normalize_accent(value))

    def language(self) -> str:
        return normalize_language(self._settings.value(_KEY_APPEARANCE_LANGUAGE, DEFAULT_LANGUAGE))

    def set_language(self, value: str) -> None:
        self._settings.setValue(_KEY_APPEARANCE_LANGUAGE, normalize_language(value))

    def show_status_messages(self) -> bool:
        return self._settings.value(_KEY_STATUS_MESSAGES, False, type=bool)

    def set_show_status_messages(self, enabled: bool) -> None:
        self._settings.setValue(_KEY_STATUS_MESSAGES, bool(enabled))

    def auto_refresh_enabled(self) -> bool:
        return self._settings.value('autoRefresh/enabled', True, type=bool)

    def set_auto_refresh_enabled(self, enabled: bool) -> None:
        self._settings.setValue('autoRefresh/enabled', bool(enabled))

    @staticmethod
    def _auto_fetch_key(path: str) -> str:
        digest = hashlib.sha256(normalize_path_key(path).encode("utf-8")).hexdigest()
        return f"autoFetch/consents_v1/{digest}"

    def auto_fetch_consent(self, path: str):
        from git_visualizer.domain.models.auto_fetch import AutoFetchConsent
        raw = self._settings.value(self._auto_fetch_key(path))
        if not isinstance(raw, str):
            return None
        try:
            consent = AutoFetchConsent.decode(json.loads(raw))
        except (ValueError, TypeError):
            return None
        if consent is None or normalize_path_key(str(consent.location.worktree.path)) != normalize_path_key(path):
            return None
        return consent

    def set_auto_fetch_consent(self, consent) -> None:
        self._settings.setValue(self._auto_fetch_key(str(consent.location.worktree.path)),
                                json.dumps(consent.encode(), ensure_ascii=True))

    def remove_auto_fetch_consent(self, path: str) -> None:
        self._settings.remove(self._auto_fetch_key(path))

    def favorite_repositories(self) -> tuple[FavoriteRepository, ...]:
        raw = self._settings.value(_KEY_FAVORITES)
        if not isinstance(raw, str):
            return ()
        try:
            entries = json.loads(raw)
        except (ValueError, TypeError):
            return ()
        if not isinstance(entries, list):
            return ()
        result, keys, paths = [], set(), set()
        for value in entries:
            favorite = FavoriteRepository.decode(value)
            if favorite is None:
                continue
            path_key = normalize_path_key(favorite.path)
            if path_key in paths or (favorite.tab_key is not None and favorite.tab_key in keys):
                continue
            result.append(favorite)
            paths.add(path_key)
            if favorite.tab_key is not None:
                keys.add(favorite.tab_key)
            if len(result) >= MAX_FAVORITE_REPOSITORIES:
                break
        return tuple(result)

    def _save_favorites(self, entries: Sequence[FavoriteRepository]) -> None:
        self._settings.setValue(_KEY_FAVORITES, json.dumps([entry.encode() for entry in entries], ensure_ascii=True))

    def favorite_for_path(self, path: str) -> FavoriteRepository | None:
        key = normalize_path_key(path)
        return next((entry for entry in self.favorite_repositories() if normalize_path_key(entry.path) == key), None)

    def favorite_for_location(self, location: RepositoryLocation) -> FavoriteRepository | None:
        return next((entry for entry in self.favorite_repositories() if entry.matches(location)), None)

    def favorite_conflict(self, location: RepositoryLocation) -> FavoriteRepository | None:
        path_key = normalize_path_key(str(location.worktree.path))
        return next((entry for entry in self.favorite_repositories()
                     if not entry.matches(location) and (entry.tab_key == location.tab_key or
                           normalize_path_key(entry.path) == path_key)), None)

    def add_favorite(self, location: RepositoryLocation) -> FavoriteMutation:
        entries = self.favorite_repositories()
        if any(entry.matches(location) for entry in entries):
            return FavoriteMutation.EXISTS
        if self.favorite_conflict(location) is not None:
            return FavoriteMutation.CONFLICT
        if len(entries) >= MAX_FAVORITE_REPOSITORIES:
            return FavoriteMutation.LIMIT
        self._save_favorites((*entries, FavoriteRepository.from_location(location)))
        return FavoriteMutation.ADDED

    def remove_favorite(self, entry: FavoriteRepository) -> FavoriteMutation:
        entries = self.favorite_repositories()
        if entry not in entries:
            return FavoriteMutation.STALE
        self._save_favorites(tuple(item for item in entries if item != entry))
        return FavoriteMutation.REMOVED

    def replace_favorite(self, previous: FavoriteRepository, location: RepositoryLocation) -> FavoriteMutation:
        # New identity requires explicit confirmation by the caller; the
        # same verified physical object may refresh its canonical path.
        entries = list(self.favorite_repositories())
        if previous not in entries:
            return FavoriteMutation.STALE
        candidate = FavoriteRepository.from_location(location)
        path_key = normalize_path_key(candidate.path)
        others = [entry for entry in entries if entry != previous]
        if any(entry.matches(location) for entry in others):
            # Never duplicate an already-favorited same physical object.
            self._save_favorites(others)
            return FavoriteMutation.REPLACED
        if any(entry.tab_key == location.tab_key or normalize_path_key(entry.path) == path_key for entry in others):
            return FavoriteMutation.CONFLICT
        entries[entries.index(previous)] = candidate
        self._save_favorites(entries)
        return FavoriteMutation.REPLACED

    def recent_repositories(self) -> tuple[str, ...]:
        """Недавние репозитории по последнему использованию (не больше лимита)."""
        return _read_paths(
            self._settings.value(_KEY_RECENT_REPOSITORIES)
        )[:MAX_RECENT_REPOSITORIES]

    def set_recent_repositories(self, paths: Sequence[str]) -> None:
        cleaned = _clean_paths(paths)[:MAX_RECENT_REPOSITORIES]
        self._settings.setValue(_KEY_RECENT_REPOSITORIES, cleaned)
        # Для репозиториев вне «Недавних» положения графа больше не нужны.
        self.prune_graph_view_states(cleaned)

    def add_recent_repository(self, path: str) -> tuple[str, ...]:
        """Добавляет путь первым и сохраняет; возвращает обновлённый список."""
        repositories = remember_recent_repository(
            self.recent_repositories(), path
        )
        self.set_recent_repositories(repositories)
        return repositories

    def remove_recent_repository(self, path: str) -> tuple[str, ...]:
        """Убирает путь из списка и сохраняет; возвращает обновлённый список."""
        repositories = forget_recent_repository(self.recent_repositories(), path)
        self.set_recent_repositories(repositories)
        return repositories

    # --- окно и панели ---

    def window_geometry(self) -> QByteArray | None:
        """Сохранённая геометрия окна (``QMainWindow.saveGeometry``)."""
        return _read_byte_array(self._settings.value(_KEY_WINDOW_GEOMETRY))

    def set_window_geometry(self, geometry: QByteArray) -> None:
        self._settings.setValue(_KEY_WINDOW_GEOMETRY, geometry)

    def main_splitter_state(self) -> QByteArray | None:
        return _read_byte_array(self._settings.value(_KEY_MAIN_SPLITTER_STATE))

    def set_main_splitter_state(self, state: QByteArray) -> None:
        self._settings.setValue(_KEY_MAIN_SPLITTER_STATE, state)

    def body_splitter_state(self) -> QByteArray | None:
        return _read_byte_array(self._settings.value(_KEY_BODY_SPLITTER_STATE))

    def set_body_splitter_state(self, state: QByteArray) -> None:
        self._settings.setValue(_KEY_BODY_SPLITTER_STATE, state)

    # --- граф ---

    def graph_view_state(self, repository_path: str) -> GraphViewState | None:
        """Положение графа конкретного репозитория или ``None``.

        У каждого репозитория своё положение: маленький и большой графы не должны
        делить масштаб и сдвиг. Повреждённый масштаб означает «вписать граф
        автоматически», а не падение.
        """
        group = graph_view_group(repository_path)
        self._settings.beginGroup(group)
        try:
            zoom = _read_float(self._settings.value(_KEY_VIEW_ZOOM))
            if zoom is None or not (MIN_ZOOM <= zoom <= MAX_ZOOM):
                return None
            center_x = _read_float(self._settings.value(_KEY_VIEW_CENTER_X))
            center_y = _read_float(self._settings.value(_KEY_VIEW_CENTER_Y))
        finally:
            self._settings.endGroup()
        if center_x is None or center_y is None:
            return GraphViewState(zoom=zoom)
        return GraphViewState(zoom=zoom, center_x=center_x, center_y=center_y)

    def set_graph_view_state(
        self, repository_path: str, state: GraphViewState | None
    ) -> None:
        """Сохраняет положение графа репозитория; ``None`` удаляет запись.

        Для репозиториев вне «Недавних» настройки не сохраняются: такие записи
        удаляются, даже если репозиторий был в списке раньше.
        """
        group = graph_view_group(repository_path)
        if state is None:
            self._settings.remove(group)
            return
        recent = {
            normalize_path_key(path) for path in self.recent_repositories()
        }
        if normalize_path_key(repository_path) not in recent:
            self._settings.remove(group)
            return
        self._settings.beginGroup(group)
        try:
            self._settings.setValue(
                _KEY_VIEW_PATH, normalize_path_key(repository_path)
            )
            self._settings.setValue(_KEY_VIEW_ZOOM, float(state.zoom))
            if state.center_x is None or state.center_y is None:
                # Центра нет — удаляем неполную пару, чтобы не смешивать записи.
                self._settings.remove(_KEY_VIEW_CENTER_X)
                self._settings.remove(_KEY_VIEW_CENTER_Y)
            else:
                self._settings.setValue(
                    _KEY_VIEW_CENTER_X, float(state.center_x)
                )
                self._settings.setValue(
                    _KEY_VIEW_CENTER_Y, float(state.center_y)
                )
        finally:
            self._settings.endGroup()

    def prune_graph_view_states(self, recent_paths: Sequence[str]) -> None:
        """Удаляет положения графов репозиториев, которых нет в «Недавних»."""
        recent = {normalize_path_key(path) for path in _clean_paths(recent_paths)}
        for group in self._graph_view_groups():
            full_group = f"{GRAPH_VIEW_GROUP}/{group}"
            self._settings.beginGroup(full_group)
            try:
                stored_path = self._settings.value(_KEY_VIEW_PATH)
            finally:
                self._settings.endGroup()
            if (
                not isinstance(stored_path, str)
                or normalize_path_key(stored_path) not in recent
            ):
                self._settings.remove(full_group)

    def clean_up_graph_view_states(self, recent_paths: Sequence[str]) -> None:
        """Переносит прежние общие настройки графа и чистит записи вне «Недавних».

        Прежняя версия хранила один масштаб/центр на всё приложение. Переносим его
        самому свежему репозиторию из «Недавних» (последний, с которым работали),
        а затем удаляем записи репозиториев, которых в списке уже нет.
        """
        self._migrate_legacy_graph_view(recent_paths)
        self.prune_graph_view_states(recent_paths)

    def _graph_view_groups(self) -> list[str]:
        self._settings.beginGroup(GRAPH_VIEW_GROUP)
        try:
            return list(self._settings.childGroups())
        finally:
            self._settings.endGroup()

    def _migrate_legacy_graph_view(self, recent_paths: Sequence[str]) -> None:
        if not any(
            self._settings.contains(key) for key in LEGACY_GRAPH_VIEW_KEYS
        ):
            return
        zoom = _read_float(self._settings.value(_LEGACY_KEY_GRAPH_ZOOM))
        center_x = _read_float(self._settings.value(_LEGACY_KEY_GRAPH_CENTER_X))
        center_y = _read_float(self._settings.value(_LEGACY_KEY_GRAPH_CENTER_Y))
        repositories = _clean_paths(recent_paths)

        if (
            repositories
            and zoom is not None
            and MIN_ZOOM <= zoom <= MAX_ZOOM
            and self.graph_view_state(repositories[0]) is None
        ):
            state = GraphViewState(zoom=zoom)
            if center_x is not None and center_y is not None:
                state = GraphViewState(
                    zoom=zoom, center_x=center_x, center_y=center_y
                )
            self.set_graph_view_state(repositories[0], state)

        for key in LEGACY_GRAPH_VIEW_KEYS:
            self._settings.remove(key)

    # --- история ---

    def history_limit(self) -> int:
        """Лимит первоначальной загрузки коммитов; по умолчанию ``DEFAULT_HISTORY_LIMIT``."""
        return _valid_history_limit(
            self._settings.value(_KEY_HISTORY_LIMIT, DEFAULT_HISTORY_LIMIT)
        )

    def set_history_limit(self, limit: int) -> None:
        self._settings.setValue(
            _KEY_HISTORY_LIMIT, _valid_history_limit(limit)
        )

    # --- служебное ---

    def sync(self) -> None:
        """Сбрасывает настройки на диск (переживают перезапуск)."""
        self._settings.sync()

    def sync_checked(self) -> bool:
        """Explicit settings Save must not announce success after a storage error."""
        self.sync()
        return self._settings.status() == QSettings.Status.NoError
