"""Jedes Formularfeld braucht Beschriftung UND Erklärung."""
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).parents[1]
sys.path.insert(0, str(ROOT))
from custom_components.lastmanager import config_flow as cf  # noqa: E402

T = json.loads((ROOT / "custom_components/lastmanager/strings.json").read_text())
class _State:
    state = "x"
    attributes = {"options": ["a", "b"]}


class _Hass:
    class states:  # noqa: N801
        @staticmethod
        def get(_entity):
            return _State()


_ALL = {f"{k}_entity": f"select.{k}" for k in cf.SETTINGS}
_ALL["ac_charger_entity"] = "select.ac"

FORMS = {
    ("battery", "values"): __import__("voluptuous").Schema(
        cf._values_fields(_Hass, _ALL)
    ),
    ("config", "user"): cf.MAIN,
    ("config", "reconfigure"): cf.MAIN,
    ("battery", "user"): cf.BATTERY,
    ("battery", "reconfigure"): cf.BATTERY,
    ("battery", "inverter"): cf._inverter_schema(),
}
for kind in ("range", "switch", "appliance"):
    for step in ("user", "reconfigure"):
        FORMS[(kind, step)] = cf._device_schema(kind)
    FORMS[(kind, "options")] = __import__("voluptuous").Schema(
        cf._options_fields(_Hass, "select.x")
    )


def test_every_field_is_labelled_and_explained():
    for (kind, step), schema in FORMS.items():
        node = (
            T["config"]["step"][step]
            if kind == "config"
            else T["config_subentries"][kind]["step"][step]
        )
        assert node["title"] and len(node["description"]) > 40, (kind, step)
        for key in (str(k) for k in schema.schema):
            assert node["data"].get(key), (kind, step, key, "Beschriftung fehlt")
            assert len(node["data_description"].get(key, "")) > 30, (
                kind, step, key, "Erklärung fehlt",
            )


def test_no_unused_texts():
    for (kind, step), schema in FORMS.items():
        node = (
            T["config"]["step"][step]
            if kind == "config"
            else T["config_subentries"][kind]["step"][step]
        )
        keys = {str(k) for k in schema.schema}
        assert set(node["data"]) == keys, (kind, step, set(node["data"]) ^ keys)


def test_translation_files_identical_to_strings():
    for name in ("de", "en"):
        f = ROOT / f"custom_components/lastmanager/translations/{name}.json"
        assert json.loads(f.read_text()) == T
