from app.embeddings.paths import configure_hub_cache

# Hugging Face resolves its cache settings at import time.
configure_hub_cache()
