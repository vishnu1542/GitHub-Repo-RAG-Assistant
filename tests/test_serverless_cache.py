import shutil
from pathlib import Path

import pytest

from app.chunker import markdown
from app.embeddings import embedding, paths


@pytest.mark.parametrize(
    "setting",
    ["", "data/bge-small-en-v1.5", "/var/task/data/bge", "/tmp/../var/task/bge"],
)
def test_vercel_redirects_unwritable_paths(monkeypatch, setting):
    monkeypatch.setenv("VERCEL", "1")
    monkeypatch.setenv("EMBED_MODEL_DIR", setting)
    assert paths.model_directory() == Path("/tmp/bge-small-en-v1.5")


def test_explicit_scratch_and_local_paths(monkeypatch):
    monkeypatch.setenv("VERCEL", "1")
    monkeypatch.setenv("EMBED_MODEL_DIR", "/tmp/custom")
    assert paths.model_directory() == Path("/tmp/custom")
    monkeypatch.setattr(paths, "serverless", lambda: False)
    monkeypatch.setenv("EMBED_MODEL_DIR", "local/models")
    assert paths.model_directory() == Path("local/models")
    monkeypatch.delenv("EMBED_MODEL_DIR")
    assert paths.model_directory() == Path("data/bge-small-en-v1.5")


def test_cold_and_warm_serverless_model(monkeypatch, tmp_path):
    import os

    import huggingface_hub

    source = Path("data/bge-small-en-v1.5").resolve()
    if not (source / "onnx/model.onnx").is_file():
        pytest.skip("Requires cached BGE model")
    bundle = tmp_path / "var" / "task"
    bundle.mkdir(parents=True)
    scratch = tmp_path / "tmp"
    monkeypatch.chdir(bundle)
    monkeypatch.setattr(paths, "TEMP_ROOT", scratch)
    monkeypatch.setenv("VERCEL", "1")
    monkeypatch.setenv("EMBED_MODEL_DIR", "data/bge-small-en-v1.5")
    monkeypatch.setattr(embedding, "_runtime", None)
    for key in ("HF_HOME", "HF_HUB_CACHE", "HF_XET_CACHE"):
        monkeypatch.setenv(key, str(bundle))
    paths.configure_hub_cache()
    for key in ("HF_HOME", "HF_HUB_CACHE", "HF_XET_CACHE"):
        assert Path(os.environ[key]).is_relative_to(scratch)
    calls = []

    def download(repo, name, *, local_dir, token):
        assert local_dir == scratch / paths.MODEL_FOLDER
        (local_dir / ".cache" / "huggingface").mkdir(parents=True, exist_ok=True)
        target = local_dir / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source / name, target)
        calls.append(name)

    monkeypatch.setattr(huggingface_hub, "hf_hub_download", download)
    model = embedding.LocalEmbedder()
    assert len(model.embed_query("configuration")) == 384
    assert markdown._length_function(lambda _: -1)("hello") == 1
    # Simulate a fresh Python worker with a retained temporary directory.
    embedding._runtime = None
    assert len(model.embed_query("second request")) == 384
    assert calls == ["tokenizer.json", "onnx/model.onnx"]
    assert not list(bundle.iterdir())
