"""Персоны NPC: загрузка в реестр и канон-проверки валидатора."""
from __future__ import annotations

import shutil
from pathlib import Path

import pytest
import yaml

from pydantic import ValidationError

from engine.config import ConfigBundle, load_config_bundle
from engine.loader import PackLoader, PackValidationError
from engine.registry import PackManifest, PersonaDef, RegistryError, build_registry

ROOT = Path(__file__).resolve().parents[1]
PACK = ROOT / "data/packs/base_dc"
BUNDLE = load_config_bundle(ROOT)
NAT = "base_dc:npc_nat_wright"


@pytest.fixture(scope="module")
def registry():
    return PackLoader.from_bundle(BUNDLE).load()


def _copy_pack(tmp_path: Path) -> tuple[Path, Path]:
    target = tmp_path / "data/packs/base_dc"
    shutil.copytree(PACK, target)
    return tmp_path / "data/packs", target


def _load(packs_root: Path):
    return PackLoader(
        settings=BUNDLE.settings,
        rules=BUNDLE.rules,
        packs_root=packs_root,
    ).load()


def _edit_yaml(path: Path, edit) -> None:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    edit(data)
    path.write_text(
        yaml.safe_dump(data, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )


def test_registry_loads_all_personas(registry) -> None:
    assert set(registry.personas) == set(registry.characters)
    assert len(registry.personas) == 6
    nat = registry.personas[NAT]
    assert nat.identity.age == 12
    assert nat.identity.full_name == "Натали Райт"
    assert nat.nsfw == "strictly_forbidden"
    assert nat.limits
    assert nat.personality.traits
    takahashi = registry.personas["base_dc:npc_takahashi"]
    assert takahashi.identity.age is None
    assert takahashi.nsfw == "not_applicable"
    assert registry.personas["base_dc:npc_vadim_bobrov"].nsfw == "deferred_to_llm_stage"


def test_persona_model_rejects_unknown_or_invalid_fields() -> None:
    raw = {
        "identity": {
            "id": NAT,
            "full_name": "Натали Райт",
            "display_name": "Нат",
            "age": 12,
            "role": "ребёнок",
        },
        "personality": {"traits": ["наблюдательная"], "temperament": "спокойная"},
        "values": ["семья"],
        "voice": {"style": "просто", "phrases": []},
        "history": "История.",
        "hooks": [],
        "limits": ["нельзя взрослый контент"],
        "nsfw": "strictly_forbidden",
    }
    persona = PersonaDef.model_validate(raw)
    assert persona.id == NAT
    with pytest.raises(ValidationError) as nsfw_error:
        PersonaDef.model_validate({**raw, "nsfw": "maybe"})
    assert "nsfw" in str(nsfw_error.value)
    with pytest.raises(ValidationError) as values_error:
        PersonaDef.model_validate({**raw, "values": []})
    assert "values" in str(values_error.value)
    with pytest.raises(ValidationError):
        PersonaDef.model_validate({**raw, "extra": True})


def test_build_registry_rejects_persona_without_character(registry) -> None:
    nat = registry.personas[NAT]
    other = nat.model_copy(
        update={
            "identity": nat.identity.model_copy(
                update={"id": "base_dc:npc_missing"}
            )
        }
    )
    with pytest.raises(RegistryError, match="без карточки"):
        build_registry(
            _manifest(),
            tuple(registry.locations.values()),
            tuple(registry.characters.values()),
            tuple(registry.items.values()),
            registry.style,
            registry.active_locations,
            registry.svg_dir,
            personas=(other,),
        )


def test_persona_required_for_each_character(tmp_path: Path) -> None:
    packs_root, pack = _copy_pack(tmp_path)
    persona = pack / "personas/nat_wright.yaml"
    persona.unlink()
    with pytest.raises(PackValidationError, match="файл не найден") as error:
        _load(packs_root)
    assert any("persona" in issue.field for issue in error.value.issues)


def test_minor_persona_requires_strict_nsfw(tmp_path: Path) -> None:
    packs_root, pack = _copy_pack(tmp_path)
    _edit_yaml(
        pack / "personas/nat_wright.yaml",
        lambda data: data.__setitem__("nsfw", "deferred_to_llm_stage"),
    )
    with pytest.raises(PackValidationError, match="strictly_forbidden") as error:
        _load(packs_root)
    assert any("nsfw" in issue.field for issue in error.value.issues)


def test_nat_canon_age_is_enforced(tmp_path: Path) -> None:
    packs_root, pack = _copy_pack(tmp_path)

    def change(data: list[dict]) -> None:
        nat = next(row for row in data if row["id"] == NAT)
        nat["age"] = 14

    _edit_yaml(pack / "data/characters.yaml", change)
    _edit_yaml(
        pack / "personas/nat_wright.yaml",
        lambda data: data["identity"].__setitem__("age", 14),
    )
    with pytest.raises(PackValidationError, match="Нат 12 лет") as error:
        _load(packs_root)
    assert any("канон-лок" in issue.message for issue in error.value.issues)


def test_persona_age_must_match_character(tmp_path: Path) -> None:
    packs_root, pack = _copy_pack(tmp_path)
    _edit_yaml(
        pack / "personas/scarlett.yaml",
        lambda data: data["identity"].__setitem__("age", 26),
    )
    with pytest.raises(PackValidationError, match="identity.age") as error:
        _load(packs_root)
    assert any("identity.age" in issue.message for issue in error.value.issues)


def test_invalid_persona_schema_is_reported(tmp_path: Path) -> None:
    packs_root, pack = _copy_pack(tmp_path)
    _edit_yaml(
        pack / "personas/takahashi.yaml",
        lambda data: data.__setitem__("unexpected", True),
    )
    with pytest.raises(PackValidationError, match="unexpected") as error:
        _load(packs_root)
    assert any("unexpected" in issue.field for issue in error.value.issues)


def test_nsfw_policy_values_are_locked() -> None:
    from typing import get_args

    from engine.registry import NsfwPolicy

    assert set(get_args(NsfwPolicy)) == {
        "strictly_forbidden",
        "deferred_to_llm_stage",
        "not_applicable",
    }


def _manifest() -> PackManifest:
    return PackManifest.model_validate(
        {
            "id": "base_dc",
            "version": "0.1.0",
            "schema_version": 1,
            "namespace": "base_dc",
            "title": "Тест",
            "canon": "canon",
            "description": "Тест.",
            "requires": {"core": ">=0.1,<1", "packs": []},
            "data": {
                "locations": "data/locations.yaml",
                "characters": "data/characters.yaml",
                "items": "data/items.yaml",
            },
            "assets": {"svg_dir": "assets/svg/locations", "style": "assets/style.yaml"},
            "provides": {
                "locations": ["base_dc:loc_test"],
                "characters": ["base_dc:npc_test"],
                "items": ["base_dc:item_test"],
                "quests": [],
                "factions": [],
            },
            "migrations": [],
            "counts": {"locations": 1, "characters": 1, "items": 1},
        }
    )
