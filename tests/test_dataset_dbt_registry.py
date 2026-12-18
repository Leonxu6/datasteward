import json

from dm.datasets.model import Dataset, Tier, _add_dbt


def test_add_dbt_registers_seed_models_and_known_parents(tmp_path, monkeypatch):
    target = tmp_path / "target"
    target.mkdir()
    manifest = {
        "nodes": {
            "seed.project.country_codes": {
                "resource_type": "seed",
                "name": "country_codes",
                "description": "Reference countries",
            },
            "model.project.orders_dwd": {
                "resource_type": "model",
                "name": "orders_dwd",
                "description": "Clean orders",
                "fqn": ["project", "dwd", "orders_dwd"],
            },
        },
        "parent_map": {
            "model.project.orders_dwd": ["source.project.erp.raw_orders", "seed.project.country_codes"]
        },
    }
    (target / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    monkeypatch.setenv("DM_DBT_DIR", str(tmp_path))

    datasets = {"raw_orders": Dataset("raw_orders", Tier.RAW.value, "raw_orders")}
    transforms = {}
    _add_dbt(datasets, transforms)

    assert datasets["country_codes"].tier == Tier.DW.value
    assert datasets["orders_dwd"].transform == "dbt__orders_dwd"
    assert transforms["dbt__orders_dwd"].inputs == ["raw_orders", "country_codes"]
    assert transforms["dbt__orders_dwd"].outputs == ["orders_dwd"]


def test_add_dbt_does_not_replace_an_existing_governed_dataset(tmp_path, monkeypatch):
    target = tmp_path / "target"
    target.mkdir()
    manifest = {
        "nodes": {
            "model.external.orders": {
                "resource_type": "model",
                "name": "orders",
                "description": "Conflicting external model",
                "fqn": ["external", "dwd", "orders"],
            }
        },
        "parent_map": {"model.external.orders": []},
    }
    (target / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    monkeypatch.setenv("DM_DBT_DIR", str(tmp_path))

    governed = Dataset("orders", Tier.REFINED.value, "orders", source="pg_shadow")
    datasets = {"orders": governed}
    transforms = {}

    _add_dbt(datasets, transforms)

    assert datasets["orders"] is governed
    assert "dbt__orders" not in transforms


def test_add_dbt_rejects_ambiguous_short_names_across_packages(tmp_path, monkeypatch):
    target = tmp_path / "target"
    target.mkdir()
    manifest = {
        "nodes": {
            "model.finance.orders": {
                "resource_type": "model",
                "name": "orders",
                "fqn": ["finance", "dwd", "orders"],
            },
            "model.sales.orders": {
                "resource_type": "model",
                "name": "orders",
                "fqn": ["sales", "dwd", "orders"],
            },
            "model.sales.customers": {
                "resource_type": "model",
                "name": "customers",
                "fqn": ["sales", "dwd", "customers"],
            },
        },
        "parent_map": {},
    }
    (target / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    monkeypatch.setenv("DM_DBT_DIR", str(tmp_path))

    datasets = {}
    transforms = {}
    _add_dbt(datasets, transforms)

    assert "orders" not in datasets
    assert "dbt__orders" not in transforms
    assert datasets["customers"].transform == "dbt__customers"


def test_add_dbt_falls_back_from_non_text_descriptions(tmp_path, monkeypatch):
    target = tmp_path / "target"
    target.mkdir()
    manifest = {
        "nodes": {
            "seed.project.countries": {
                "resource_type": "seed",
                "name": "countries",
                "description": {"unexpected": "mapping"},
            },
            "model.project.orders": {
                "resource_type": "model",
                "name": "orders",
                "description": ["unexpected", "list"],
                "fqn": ["project", "dwd", "orders"],
            },
        },
        "parent_map": {},
    }
    (target / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    monkeypatch.setenv("DM_DBT_DIR", str(tmp_path))

    datasets = {}
    transforms = {}
    _add_dbt(datasets, transforms)

    assert datasets["countries"].description == "dbt seed"
    assert datasets["orders"].description == "dbt 模型（dwd 层）"
