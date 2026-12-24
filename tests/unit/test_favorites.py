"""FR-REPO-14: persistence by physical directory identity, not Recents or display name."""
import json
from pathlib import Path
from PySide6.QtCore import QSettings
from git_visualizer.domain.models.favorite_repository import (
    FavoriteMutation, FavoriteRepository, MAX_FAVORITE_REPOSITORIES,
)
from git_visualizer.domain.models.repository_location import DirectoryIdentity, RepositoryLocation
from git_visualizer.presentation.settings import AppSettings


def location(path: Path, identifier: int, *, common=None) -> RepositoryLocation:
    worktree=DirectoryIdentity(path=path,device=1,file_id=identifier*3+1)
    git_dir=DirectoryIdentity(path=path/".git",device=1,file_id=identifier*3+2)
    return RepositoryLocation(worktree=worktree,git_dir=git_dir,common_dir=common or git_dir)


def settings_at(tmp_path):
    return AppSettings(QSettings(str(tmp_path/"prefs.ini"),QSettings.Format.IniFormat))


def test_legacy_recents_migration_is_readonly_and_favorites_survive_restart(tmp_path):
    settings=settings_at(tmp_path)
    a=location(tmp_path/"старый A",1)
    settings.add_recent_repository(str(a.worktree.path))
    settings.sync()
    assert settings.favorite_repositories()==()
    assert not settings._settings.contains("favorites/repositories_v1")
    assert settings.recent_repositories()==(str(a.worktree.path),)
    assert settings.add_favorite(a) is FavoriteMutation.ADDED
    settings.remove_recent_repository(str(a.worktree.path))
    settings.sync()
    reopened=settings_at(tmp_path)
    assert reopened.recent_repositories()==()
    assert reopened.favorite_repositories()==(FavoriteRepository.from_location(a),)
    assert reopened.remove_favorite(reopened.favorite_repositories()[0]) is FavoriteMutation.REMOVED
    reopened.sync()
    assert settings_at(tmp_path).favorite_repositories()==()


def test_identity_dedup_linked_worktree_distinct_and_order(tmp_path):
    settings=settings_at(tmp_path)
    a=location(tmp_path/"a",1)
    alias=location(tmp_path/"alias",1)
    linked=location(tmp_path/"linked",2,common=a.common_dir)
    assert settings.add_favorite(a) is FavoriteMutation.ADDED
    assert settings.add_favorite(alias) is FavoriteMutation.EXISTS
    assert settings.add_favorite(linked) is FavoriteMutation.ADDED
    assert settings.favorite_repositories()==(FavoriteRepository.from_location(a),FavoriteRepository.from_location(linked))
    assert settings.favorite_for_location(alias)==FavoriteRepository.from_location(a)


def test_same_path_new_identity_requires_explicit_replace(tmp_path):
    settings=settings_at(tmp_path)
    old=location(tmp_path/"same",1)
    other=location(tmp_path/"other",2)
    new=location(tmp_path/"same",3)
    settings.add_favorite(old)
    settings.add_favorite(other)
    before=settings.favorite_repositories()
    assert settings.add_favorite(new) is FavoriteMutation.CONFLICT
    assert settings.favorite_repositories()==before
    assert settings.favorite_conflict(new)==before[0]
    assert settings.replace_favorite(before[0],new) is FavoriteMutation.REPLACED
    assert settings.favorite_repositories()==(FavoriteRepository.from_location(new),before[1])
    assert settings.remove_favorite(before[0]) is FavoriteMutation.STALE


def test_common_dir_replacement_is_ambiguous_even_same_tab_identity(tmp_path):
    settings=settings_at(tmp_path)
    a=location(tmp_path/"a",1)
    changed=RepositoryLocation(worktree=a.worktree,git_dir=a.git_dir,
                               common_dir=DirectoryIdentity(path=a.common_dir.path,device=1,file_id=999))
    settings.add_favorite(a)
    assert settings.favorite_for_location(changed) is None
    assert settings.add_favorite(changed) is FavoriteMutation.CONFLICT


def test_limit_never_evicts_and_invalid_identity_is_not_silently_removed(tmp_path):
    settings=settings_at(tmp_path)
    for i in range(MAX_FAVORITE_REPOSITORIES):
        assert settings.add_favorite(location(tmp_path/f"repo-{i}",i)) is FavoriteMutation.ADDED
    old=settings.favorite_repositories()
    assert len(old)==50 and settings.add_favorite(location(tmp_path/"51",51)) is FavoriteMutation.LIMIT
    assert settings.favorite_repositories()==old
    assert settings.add_favorite(location(tmp_path/"alias0",0)) is FavoriteMutation.EXISTS
    assert settings.remove_favorite(old[0]) is FavoriteMutation.REMOVED
    assert settings.add_favorite(location(tmp_path/"51",51)) is FavoriteMutation.ADDED
    assert settings.favorite_repositories()[0]==old[1]
    raw=json.dumps([{"path":str(tmp_path/"unverified"),"worktree":{"path":str(tmp_path/"unverified"),"device":1,"file_id":0}}])
    settings._settings.setValue("favorites/repositories_v1",raw)
    saved=settings.favorite_repositories()
    assert len(saved)==1 and saved[0].location is None and saved[0].openable_path
    assert settings._settings.value("favorites/repositories_v1")==raw
    assert settings.remove_favorite(saved[0]) is FavoriteMutation.REMOVED
