"""AI Studio refuses a JSON schema with optional fields («all fields must be required»): fakes in other tests would
not notice, so every schema the service sends is checked here."""

import pytest
from pydantic import BaseModel

from autotarget.pipeline import ad_mix, images


def _models(model: type[BaseModel]):
    yield model
    for field in model.model_fields.values():
        for arg in getattr(field.annotation, "__args__", ()) or (field.annotation,):
            if isinstance(arg, type) and issubclass(arg, BaseModel):
                yield from _models(arg)


@pytest.mark.parametrize("schema", [images.Scenes, ad_mix._Verdict, ad_mix._Fixes, ad_mix.Flat6])
def test_every_field_is_required(schema):
    for model in _models(schema):
        js = model.model_json_schema()
        assert set(js.get("required", [])) == set(js["properties"]), model.__name__


def test_scene_for_drawing_has_no_brands_and_repeats_the_no_text_rule():
    out = images.safe("Стример у монитора, на столе смартфон с открытым Telegram и iPhone")
    assert "Telegram" not in out and "iPhone" not in out and out.endswith(images.SAFE_TAIL)
    assert len(images.safe("а" * 1000)) <= images.MAX_SCENE


def test_forbidden_wishes_are_refused_by_code_before_any_model():
    assert images.refused_by_code("девушка в бикини")
    assert images.refused_by_code("надпись СКИДКА")
    assert not images.refused_by_code("букет белых роз в вазе")
    assert not images.refused_by_code("волосы дыбом, как после удара током")
