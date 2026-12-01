"""How well an image fits a Russian phrase: multilingual CLIP, run locally (no API, nothing leaves the server).

Optional: needs the `vision` extra (sentence-transformers, CPU torch). Without it, or if the model cannot load,
`fit` returns None and the market treats the image as neutral. Models download once from Hugging Face:
`clip-ViT-B-32` (images) and `clip-ViT-B-32-multilingual-v1` (texts), Apache-2.0 / MIT.
"""

import hashlib
import io
import logging
from functools import lru_cache

log = logging.getLogger(__name__)
IMAGE_MODEL = "clip-ViT-B-32"
TEXT_MODEL = "sentence-transformers/clip-ViT-B-32-multilingual-v1"
ENABLED = True  # tests switch it off: no model load


@lru_cache(maxsize=1)
def _models():
    try:
        from sentence_transformers import SentenceTransformer

        return SentenceTransformer(IMAGE_MODEL, device="cpu"), SentenceTransformer(TEXT_MODEL, device="cpu")
    except Exception as exc:  # not installed, no network for the first download, …
        log.info("vision off: %s", exc)
        return None


@lru_cache(maxsize=512)
def _image_vector(digest: str, data: bytes):
    from PIL import Image

    image_model, _ = _models()
    return image_model.encode(Image.open(io.BytesIO(data)).convert("RGB"), normalize_embeddings=True)


@lru_cache(maxsize=2048)
def _text_vector(text: str):
    _, text_model = _models()
    return text_model.encode(text, normalize_embeddings=True)


def fit(data: bytes | None, text: str) -> float | None:
    """Cosine similarity of the image and the text, ≈0.1 (unrelated) … 0.35 (fits); None when unknown."""
    if not ENABLED or not data or not text or _models() is None:
        return None
    try:
        image = _image_vector(hashlib.md5(data).hexdigest(), data)
        return float(image @ _text_vector(text))
    except Exception as exc:  # a broken image must not stop the simulation
        log.warning("vision: %s", exc)
        return None
