"""Tests for moving caches left at their pre-3.4 locations."""

from __future__ import annotations

from conftest import load

move_legacy_dir = load("cache_dirs").move_legacy_dir


def test_moves_old_dir_into_place(tmp_path) -> None:
    old = tmp_path / "fraimic_cache"
    (old / "items").mkdir(parents=True)
    (old / "items" / "a.bin").write_bytes(b"a")
    new = tmp_path / ".cache" / "fraimic" / "artwork"

    move_legacy_dir(old, new)

    assert not old.exists()
    assert (new / "items" / "a.bin").read_bytes() == b"a"


def test_drops_old_dir_when_new_one_exists(tmp_path) -> None:
    old = tmp_path / "old"
    old.mkdir()
    (old / "stale").write_bytes(b"old")
    new = tmp_path / "new"
    new.mkdir()
    (new / "current").write_bytes(b"new")

    move_legacy_dir(old, new)

    assert not old.exists()
    assert sorted(path.name for path in new.iterdir()) == ["current"]


def test_missing_old_dir_is_a_no_op(tmp_path) -> None:
    move_legacy_dir(tmp_path / "absent", tmp_path / "new")
    assert not (tmp_path / "new").exists()
